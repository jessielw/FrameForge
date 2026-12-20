//! Progress output.
//!
//! Text mode keeps the lines callers have always matched on ("Source index completed",
//! "Encode index completed", "No de-interlacing detected", "Finished generating N 'B' frames",
//! "Folder creation completed", "Generating a few sync frames", "Output: <path>").
//!
//! JSON mode prints one object per line on stdout:
//!     {"event": "step", "step": "...", "message": "...", "progress": 10}
//!     {"event": "log", "level": "info" | "warning", "message": "..."}
//!     {"event": "sync", "message": "...", ...}
//!     {"event": "image", "kind": "img_comparison", "path": "...", "frame": 1, "progress": 52}
//!     {"event": "done", "output": "...", "progress": 100}
//!     {"event": "error", "message": "..."}

use std::io::Write;
use std::path::Path;

use serde_json::{Map, Value, json};

#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
pub enum ProgressFormat {
    Text,
    Json,
}

pub struct Reporter {
    fmt: ProgressFormat,
    progress: u32,
}

impl Reporter {
    pub fn new(fmt: ProgressFormat) -> Self {
        Self { fmt, progress: 0 }
    }

    fn json(&self, value: Value) {
        let mut out = std::io::stdout().lock();
        let _ = writeln!(out, "{value}");
        let _ = out.flush();
    }

    fn text(&self, message: &str, error: bool) {
        if error {
            let mut err = std::io::stderr().lock();
            let _ = writeln!(err, "{message}");
        } else {
            let mut out = std::io::stdout().lock();
            let _ = writeln!(out, "{message}");
            let _ = out.flush();
        }
    }

    fn advance(&mut self, progress: Option<u32>) {
        if let Some(p) = progress {
            self.progress = self.progress.max(p.min(100));
        }
    }

    pub fn step(&mut self, step: &str, message: &str, progress: Option<u32>) {
        self.advance(progress);
        match self.fmt {
            ProgressFormat::Json => self.json(json!({
                "event": "step", "step": step, "message": message.trim(), "progress": self.progress
            })),
            ProgressFormat::Text => self.text(message, false),
        }
    }

    pub fn info(&self, message: &str) {
        match self.fmt {
            ProgressFormat::Json => {
                self.json(json!({"event": "log", "level": "info", "message": message.trim()}))
            }
            ProgressFormat::Text => self.text(message, false),
        }
    }

    pub fn warning(&self, message: &str) {
        match self.fmt {
            ProgressFormat::Json => {
                self.json(json!({"event": "log", "level": "warning", "message": message.trim()}))
            }
            ProgressFormat::Text => self.text(&format!("WARNING: {message}"), true),
        }
    }

    pub fn sync(&self, message: &str, data: Map<String, Value>) {
        match self.fmt {
            ProgressFormat::Json => {
                let mut obj = Map::new();
                obj.insert("event".into(), "sync".into());
                obj.insert("message".into(), message.into());
                obj.extend(data);
                self.json(Value::Object(obj));
            }
            ProgressFormat::Text => self.text(message, false),
        }
    }

    pub fn image(&mut self, kind: &str, path: &Path, frame: usize, progress: u32) {
        self.advance(Some(progress));
        match self.fmt {
            ProgressFormat::Json => self.json(json!({
                "event": "image", "kind": kind, "path": path.to_string_lossy(),
                "frame": frame, "progress": self.progress
            })),
            ProgressFormat::Text => self.text(
                &format!(
                    "Writing file: {}, frame: {frame}",
                    path.file_name().unwrap_or_default().to_string_lossy()
                ),
                false,
            ),
        }
    }

    pub fn done(&mut self, output: &Path) {
        self.progress = 100;
        match self.fmt {
            ProgressFormat::Json => self.json(json!({
                "event": "done", "output": output.to_string_lossy(), "progress": 100
            })),
            ProgressFormat::Text => self.text(&format!("\nOutput: {}", output.display()), false),
        }
    }

    pub fn error(&self, message: &str) {
        match self.fmt {
            ProgressFormat::Json => self.json(json!({"event": "error", "message": message})),
            ProgressFormat::Text => self.text(message, true),
        }
    }
}
