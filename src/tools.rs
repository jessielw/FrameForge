//! Finding and running ffmpeg/ffprobe, and running jobs on a few threads.

use std::env;
use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc;

use anyhow::{Context, Result, bail};

#[derive(Debug, Clone)]
pub struct Tools {
    pub ffmpeg: PathBuf,
    pub ffprobe: PathBuf,
}

impl Tools {
    /// Explicit paths first, then next to this executable, then PATH.
    pub fn locate(ffmpeg: Option<PathBuf>, ffprobe: Option<PathBuf>) -> Result<Self> {
        let ffmpeg = match ffmpeg {
            Some(p) => p,
            None => find_tool("ffmpeg")
                .context("ffmpeg not found: put it on PATH, next to FrameForge, or pass --ffmpeg")?,
        };
        let ffprobe = match ffprobe {
            Some(p) => p,
            None => sibling(&ffmpeg, "ffprobe")
                .or_else(|| find_tool("ffprobe"))
                .context("ffprobe not found: put it on PATH, next to ffmpeg, or pass --ffprobe")?,
        };
        Ok(Self { ffmpeg, ffprobe })
    }

    pub fn ffmpeg(&self) -> Command {
        let mut cmd = command(&self.ffmpeg);
        cmd.args(["-hide_banner", "-nostdin"]);
        cmd
    }

    pub fn ffprobe(&self) -> Command {
        command(&self.ffprobe)
    }
}

fn exe_name(name: &str) -> String {
    format!("{name}{}", env::consts::EXE_SUFFIX)
}

fn sibling(of: &Path, name: &str) -> Option<PathBuf> {
    let candidate = of.parent()?.join(exe_name(name));
    candidate.is_file().then_some(candidate)
}

pub fn find_tool(name: &str) -> Option<PathBuf> {
    if let Ok(me) = env::current_exe()
        && let Some(found) = sibling(&me, name)
    {
        return Some(found);
    }
    let file = exe_name(name);
    env::split_paths(&env::var_os("PATH")?)
        .map(|dir| dir.join(&file))
        .find(|p| p.is_file())
}

fn command(program: impl AsRef<OsStr>) -> Command {
    let mut cmd = Command::new(program);
    cmd.stdin(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

/// Run to completion; an error carries the last lines of stderr.
pub fn run(cmd: &mut Command) -> Result<Output> {
    let output = cmd
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .with_context(|| format!("could not start {:?}", cmd.get_program()))?;
    check(cmd, output)
}

fn check(cmd: &Command, output: Output) -> Result<Output> {
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let tail: Vec<&str> = stderr.lines().rev().take(6).collect();
        let tail: Vec<&str> = tail.into_iter().rev().collect();
        bail!(
            "{} failed ({}): {}",
            Path::new(cmd.get_program())
                .file_stem()
                .unwrap_or_default()
                .to_string_lossy(),
            output.status,
            tail.join(" | ")
        );
    }
    Ok(output)
}

/// [`run`], writing `input` to the program's stdin.
pub fn run_with_input(cmd: &mut Command, input: &[u8]) -> Result<Output> {
    use std::io::Write;
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("could not start {:?}", cmd.get_program()))?;
    let mut stdin = child.stdin.take().context("no stdin")?;
    let output = std::thread::scope(|scope| {
        // a program that fails early stops reading; its error is in the output below
        scope.spawn(move || {
            let _ = stdin.write_all(input);
        });
        child.wait_with_output()
    })
    .with_context(|| format!("{:?} failed", cmd.get_program()))?;
    check(cmd, output)
}

/// How many ffmpeg processes to run at once (each one decodes with several threads itself).
pub fn default_workers() -> usize {
    let cores = std::thread::available_parallelism().map_or(4, |n| n.get());
    (cores / 2).clamp(1, 6)
}

/// `f` over `items` on `workers` threads; `done(i, result)` is called on this thread in item order.
pub fn par_ordered<T, R, F, D>(items: &[T], workers: usize, f: F, mut done: D) -> Result<()>
where
    T: Sync,
    R: Send,
    F: Fn(&T) -> Result<R> + Sync,
    D: FnMut(usize, R) -> Result<()>,
{
    if items.is_empty() {
        return Ok(());
    }
    let next = AtomicUsize::new(0);
    let (tx, rx) = mpsc::channel::<(usize, Result<R>)>();
    std::thread::scope(|scope| -> Result<()> {
        for _ in 0..workers.clamp(1, items.len()) {
            let tx = tx.clone();
            let (next, f) = (&next, &f);
            scope.spawn(move || {
                loop {
                    let i = next.fetch_add(1, Ordering::Relaxed);
                    if i >= items.len() {
                        break;
                    }
                    let failed = {
                        let r = f(&items[i]);
                        let failed = r.is_err();
                        if tx.send((i, r)).is_err() {
                            break;
                        }
                        failed
                    };
                    if failed {
                        // stop handing out work; the receiver reports the error
                        next.store(items.len(), Ordering::Relaxed);
                    }
                }
            });
        }
        drop(tx);
        let mut pending: Vec<Option<R>> = (0..items.len()).map(|_| None).collect();
        let mut emitted = 0;
        for (i, r) in rx {
            pending[i] = Some(r?);
            while emitted < items.len() {
                match pending[emitted].take() {
                    Some(value) => {
                        done(emitted, value)?;
                        emitted += 1;
                    }
                    None => break,
                }
            }
        }
        Ok(())
    })
}

/// `f` over `items` on `workers` threads, results in item order.
pub fn par_map<T, R, F>(items: &[T], workers: usize, f: F) -> Result<Vec<R>>
where
    T: Sync,
    R: Send,
    F: Fn(&T) -> Result<R> + Sync,
{
    let mut out = Vec::with_capacity(items.len());
    par_ordered(items, workers, f, |_, r| {
        out.push(r);
        Ok(())
    })?;
    Ok(out)
}
