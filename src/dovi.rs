//! Dolby Vision profile 5 on the CPU.
//!
//! Profile 5 has no HDR10 base layer: its pixels are IPT-PQ-c2 that only look right after the
//! per-frame reshaping in the RPU. FFmpeg decodes the RPU (the `showinfo` filter prints it), and
//! this module applies it the way libplacebo does (checked against it: 67 dB PSNR), giving PQ
//! BT.2020 RGB that the normal tone mapping takes from there. No GPU is needed.

use anyhow::{Context, Result, bail};

/// One reshaping piece: a polynomial in the component's own value, or MMR (all three components).
#[derive(Debug, Clone, PartialEq)]
enum Piece {
    Poly([f32; 3]),
    Mmr { constant: f32, coef: Vec<[f32; 7]> },
}

#[derive(Debug, Clone, PartialEq)]
struct Curve {
    /// Piece boundaries, normalized to 0..1.
    pivots: Vec<f32>,
    pieces: Vec<Piece>,
}

/// The parts of a frame's RPU needed to get PQ BT.2020 RGB from its pixels.
#[derive(Debug, Clone, PartialEq)]
pub struct Rpu {
    curves: [Curve; 3],
    /// Reshaped IPT (minus `offset`) to PQ-encoded LMS.
    ycc_to_lms: [[f32; 3]; 3],
    offset: [f32; 3],
    /// Linear LMS to linear BT.2020 RGB.
    lms_to_rgb: [[f32; 3]; 3],
}

/// The text between `key={` and its matching `}`.
fn braced<'a>(text: &'a str, key: &str) -> Option<&'a str> {
    let start = text.find(&format!("{key}={{"))? + key.len() + 2;
    let mut depth = 1;
    for (i, c) in text[start..].char_indices() {
        match c {
            '{' => depth += 1,
            '}' => {
                depth -= 1;
                if depth == 0 {
                    return Some(&text[start..start + i]);
                }
            }
            _ => {}
        }
    }
    None
}

fn numbers(text: &str) -> Vec<f64> {
    text.split(|c: char| !(c.is_ascii_digit() || c == '-' || c == '.'))
        .filter_map(|t| t.parse().ok())
        .collect()
}

/// The `{...}` groups inside `text`, one per piece.
fn groups(text: &str) -> Vec<Vec<f64>> {
    text.split('{')
        .skip(1)
        .map(|g| numbers(g.split('}').next().unwrap_or("")))
        .collect()
}

fn int_after(text: &str, key: &str) -> Option<i64> {
    let start = text.find(&format!("{key}="))? + key.len() + 1;
    let end = text[start..]
        .find(|c: char| !(c.is_ascii_digit() || c == '-'))
        .map_or(text.len(), |e| start + e);
    text[start..end].parse().ok()
}

fn matrix(values: &[f64]) -> Option<[[f32; 3]; 3]> {
    (values.len() == 9).then(|| std::array::from_fn(|r| std::array::from_fn(|c| values[r * 3 + c] as f32)))
}

fn mul(a: &[[f32; 3]; 3], b: &[[f32; 3]; 3]) -> [[f32; 3]; 3] {
    std::array::from_fn(|r| std::array::from_fn(|c| (0..3).map(|k| a[r][k] * b[k][c]).sum()))
}

/// Dolby Vision's LMS is BT.2020-referred Hunt-Pointer-Estevez LMS; this takes it back to RGB
/// (the matrix libplacebo uses).
const HPE_LMS_TO_RGB: [[f32; 3]; 3] = [
    [3.064_418_8, -2.165_976_8, 0.101_558_18],
    [-0.656_121_1, 1.785_541_2, -0.129_437_49],
    [0.017_363_21, -0.047_251_54, 1.030_042_5],
];

impl Rpu {
    /// Read the first frame's RPU from `showinfo`'s log (FFmpeg 5.0 or newer).
    pub fn from_showinfo(log: &str) -> Result<Self> {
        let Some(at) = log.find("Dolby Vision Metadata:") else {
            bail!("ffmpeg gave no Dolby Vision metadata for the frame");
        };
        let meta = &log[at..];
        if int_after(meta, "coef_data_type").unwrap_or(0) != 0 {
            bail!("Dolby Vision metadata with floating point coefficients isn't supported");
        }
        let denom = 2f64.powi(int_after(meta, "coef_log2_denom").context("no coef_log2_denom")? as i32);
        let bl_max =
            (2f64.powi(int_after(meta, "bl_bit_depth").context("no bl_bit_depth")? as i32) - 1.0).max(1.0);

        let mut curves = Vec::new();
        for c in 0..3 {
            let start = meta
                .find(&format!("channel {c}:"))
                .context("missing a reshaping channel")?;
            let end = meta[start + 1..]
                .find("channel ")
                .or_else(|| meta[start..].find("color metadata").map(|e| e - 1))
                .map_or(meta.len(), |e| start + 1 + e);
            let text = &meta[start..end];
            let field = |key: &str| braced(text, key).with_context(|| format!("no {key} in channel {c}"));
            let pivots: Vec<f32> = numbers(field("pivots")?)
                .iter()
                .map(|&p| (p / bl_max) as f32)
                .collect();
            let idc = numbers(field("mapping_idc")?);
            let poly = groups(field("poly_coef")?);
            let mmr_order = numbers(field("mmr_order")?);
            let mmr_constant = numbers(field("mmr_constant")?);
            let mmr = groups(field("mmr_coef")?);
            if pivots.len() < 2 || idc.len() != pivots.len() - 1 {
                bail!("unreadable reshaping curve for channel {c}");
            }
            let pieces = (0..idc.len())
                .map(|i| match idc[i] as i64 {
                    0 => {
                        let p = poly.get(i).context("missing polynomial")?;
                        let k = |j: usize| p.get(j).map_or(0.0, |v| (v / denom) as f32);
                        Ok(Piece::Poly([k(0), k(1), k(2)]))
                    }
                    1 => {
                        let order = *mmr_order.get(i).context("missing MMR order")? as usize;
                        let coef = mmr.get(i).context("missing MMR coefficients")?;
                        if coef.len() < order * 7 {
                            bail!("short MMR coefficients");
                        }
                        Ok(Piece::Mmr {
                            constant: (mmr_constant.get(i).copied().unwrap_or(0.0) / denom) as f32,
                            coef: coef
                                .chunks(7)
                                .take(order)
                                .map(|k| std::array::from_fn(|j| (k[j] / denom) as f32))
                                .collect(),
                        })
                    }
                    other => bail!("unknown Dolby Vision mapping method {other}"),
                })
                .collect::<Result<Vec<_>>>()?;
            curves.push(Curve { pivots, pieces });
        }
        let ycc = matrix(&numbers(
            braced(meta, "ycc_to_rgb_matrix").context("no ycc_to_rgb_matrix")?,
        ))
        .context("bad ycc_to_rgb_matrix")?;
        let offset = numbers(braced(meta, "ycc_to_rgb_offset").context("no ycc_to_rgb_offset")?);
        if offset.len() != 3 {
            bail!("bad ycc_to_rgb_offset");
        }
        let rgb_to_lms = matrix(&numbers(
            braced(meta, "rgb_to_lms_matrix").context("no rgb_to_lms_matrix")?,
        ))
        .context("bad rgb_to_lms_matrix")?;
        let curves: [Curve; 3] = curves
            .try_into()
            .map_err(|_| anyhow::anyhow!("missing reshaping curves"))?;
        Ok(Self {
            curves,
            ycc_to_lms: ycc,
            offset: [offset[0] as f32, offset[1] as f32, offset[2] as f32],
            lms_to_rgb: mul(&HPE_LMS_TO_RGB, &rgb_to_lms),
        })
    }

    fn reshape(&self, c: usize, s: [f32; 3]) -> f32 {
        let curve = &self.curves[c];
        let v = s[c];
        let i = curve.pivots[1..curve.pivots.len() - 1].partition_point(|&p| p <= v);
        let out = match &curve.pieces[i] {
            Piece::Poly([c0, c1, c2]) => c0 + v * (c1 + v * c2),
            Piece::Mmr { constant, coef } => {
                let [y, u, w] = s;
                let sig = [y, u, w, y * u, y * w, u * w, y * u * w];
                let mut acc = *constant;
                let mut pow = sig;
                for (k, row) in coef.iter().enumerate() {
                    if k > 0 {
                        for j in 0..7 {
                            pow[j] *= sig[j];
                        }
                    }
                    acc += (0..7).map(|j| row[j] * pow[j]).sum::<f32>();
                }
                acc
            }
        };
        out.clamp(0.0, 1.0)
    }

    /// One pixel: Y, Cb, Cr in 0..1 (full range codes) to PQ BT.2020 R, G, B in 0..1.
    pub fn pixel(&self, ycc: [f32; 3]) -> [f32; 3] {
        let ipt: [f32; 3] = std::array::from_fn(|c| self.reshape(c, ycc) - self.offset[c]);
        let lms: [f32; 3] =
            std::array::from_fn(|r| pq_eotf((0..3).map(|k| self.ycc_to_lms[r][k] * ipt[k]).sum()));
        std::array::from_fn(|r| pq_oetf((0..3).map(|k| self.lms_to_rgb[r][k] * lms[k]).sum()))
    }

    /// Planar yuv444p16le (Y, then Cb, then Cr) to packed rgb48le, on all cores.
    pub fn convert(&self, planes: &[u8], width: usize, height: usize) -> Result<Vec<u8>> {
        let n = width * height;
        if planes.len() != n * 6 {
            bail!("ffmpeg gave {} bytes for a {width}x{height} frame", planes.len());
        }
        let sample = |plane: usize, i: usize| {
            let at = (plane * n + i) * 2;
            u16::from_le_bytes([planes[at], planes[at + 1]]) as f32 / 65535.0
        };
        let mut out = vec![0u8; n * 6];
        let threads = std::thread::available_parallelism().map_or(4, |t| t.get());
        let rows = height.div_ceil(threads).max(1);
        std::thread::scope(|scope| {
            for (chunk, block) in out.chunks_mut(rows * width * 6).enumerate() {
                scope.spawn(move || {
                    let first = chunk * rows * width;
                    for (j, px) in block.as_chunks_mut::<6>().0.iter_mut().enumerate() {
                        let i = first + j;
                        let rgb = self.pixel([sample(0, i), sample(1, i), sample(2, i)]);
                        for (c, v) in rgb.iter().enumerate() {
                            let code = (v * 65535.0).round() as u16;
                            px[c * 2..c * 2 + 2].copy_from_slice(&code.to_le_bytes());
                        }
                    }
                });
            }
        });
        Ok(out)
    }
}

const M1: f32 = 2610.0 / 16384.0;
const M2: f32 = 2523.0 / 4096.0 * 128.0;
const C1: f32 = 3424.0 / 4096.0;
const C2: f32 = 2413.0 / 4096.0 * 32.0;
const C3: f32 = 2392.0 / 4096.0 * 32.0;

fn pq_eotf(e: f32) -> f32 {
    let p = e.clamp(0.0, 1.0).powf(1.0 / M2);
    ((p - C1).max(0.0) / (C2 - C3 * p)).powf(1.0 / M1)
}

fn pq_oetf(y: f32) -> f32 {
    let p = y.clamp(0.0, 1.0).powf(M1);
    ((C1 + C2 * p) / (1.0 + C3 * p)).powf(M2)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Frame 2398 of a Dolby Vision profile 5 sample, as FFmpeg 9.1's showinfo prints it.
    const LOG: &str = "side data - Dolby Vision Metadata:     rpu_type=2; rpu_format=18; vdr_rpu_profile=0; vdr_rpu_level=0; chroma_resampling_explicit_filter_flag=0; coef_data_type=0; coef_log2_denom=23; vdr_rpu_normalized_idc=1; bl_video_full_range_flag=1; bl_bit_depth=10; el_bit_depth=10; vdr_bit_depth=12; spatial_resampling_filter_flag=0; el_spatial_resampling_filter_flag=0; disable_residual_flag=1
    data mapping: vdr_rpu_id=0; mapping_color_space=0; mapping_chroma_format_idc=0; nlq_method_idc=-1; num_x_partitions=1; num_y_partitions=1
      channel 0: pivots={ 0 6 11 21 42 256 512 768 1023 }; mapping_idc={ 0 0 0 0 0 0 0 0 }; poly_order={ 2 2 2 2 2 2 2 2 }; poly_coef={ {48134, 27204106, -474422112} {82764, 20509740, -282080320} {96659, 16851078, -86966856} {101329, 15854833, -54448308} {223406, 10998797, -8714198} {412095, 8936588, -3420162} {1326450, 5816894, -839344} {2592417, 2515076, 1322763} }; mmr_order={ 0 0 0 0 0 0 0 0 }; mmr_constant={ 0 0 0 0 0 0 0 0 }; mmr_coef={ {} {} {} {} {} {} {} {} }; nlq_offset=0; vdr_in_max=0;       channel 1: pivots={ 0 1023 }; mapping_idc={ 0 }; poly_order={ 1 }; poly_coef={ {-2154351, 12966612, 0} }; mmr_order={ 0 }; mmr_constant={ 0 }; mmr_coef={ {} }; nlq_offset=0; vdr_in_max=0;       channel 2: pivots={ 0 1023 }; mapping_idc={ 0 }; poly_order={ 1 }; poly_coef={ {-2197239, 12955629, 0} }; mmr_order={ 0 }; mmr_constant={ 0 }; mmr_coef={ {} }; nlq_offset=0; vdr_in_max=0;     color metadata: dm_metadata_id=0; scene_refresh_flag=0; ycc_to_rgb_matrix={ 1.000000 0.097534 0.205200 1.000000 -0.113892 0.133179 1.000000 0.032593 -0.676880 }; ycc_to_rgb_offset={ 0.000000 0.500000 0.500000 }; rgb_to_lms_matrix={ 1.042542 -0.021301 -0.021301 -0.021301 1.042542 -0.021301 -0.021301 -0.021301 1.042542 }; signal_eotf=65535; source_min_pq=7; source_max_pq=3079; source_diagonal=42;";

    #[test]
    fn reads_the_rpu() {
        let rpu = Rpu::from_showinfo(LOG).unwrap();
        assert_eq!(rpu.curves[0].pieces.len(), 8);
        assert_eq!(rpu.curves[1].pivots, vec![0.0, 1.0]);
        let Piece::Poly(k) = &rpu.curves[0].pieces[7] else {
            panic!()
        };
        assert!((k[0] - 2592417.0 / 8388608.0).abs() < 1e-7);
        assert_eq!(rpu.offset, [0.0, 0.5, 0.5]);
        assert!(Rpu::from_showinfo("no metadata here").is_err());
    }

    #[test]
    fn matches_the_reference_math() {
        // Expected values from the numpy prototype that matched libplacebo.
        let rpu = Rpu::from_showinfo(LOG).unwrap();
        for (ycc, want) in [
            ([0.5, 0.5, 0.5], [0.491_795_f32, 0.477_264, 0.472_959]),
            ([0.2, 0.45, 0.55], [0.236_15, 0.277_888, 0.175_139]),
        ] {
            let got = rpu.pixel(ycc);
            for c in 0..3 {
                assert!((got[c] - want[c]).abs() < 2e-4, "{ycc:?}: {got:?} vs {want:?}");
            }
        }
    }

    #[test]
    fn mmr_pieces() {
        let log = LOG.replacen(
            "channel 1: pivots={ 0 1023 }; mapping_idc={ 0 }; poly_order={ 1 }; poly_coef={ {-2154351, 12966612, 0} }; mmr_order={ 0 }; mmr_constant={ 0 }; mmr_coef={ {} }",
            "channel 1: pivots={ 0 1023 }; mapping_idc={ 1 }; poly_order={ 0 }; poly_coef={ {0, 0, 0} }; mmr_order={ 1 }; mmr_constant={ 4194304 }; mmr_coef={ { 0 8388608 0 0 0 0 0} }",
            1,
        );
        let rpu = Rpu::from_showinfo(&log).unwrap();
        // 0.5 + 1.0 * Cb
        assert!((rpu.reshape(1, [0.3, 0.25, 0.7]) - 0.75).abs() < 1e-6);
    }
}
