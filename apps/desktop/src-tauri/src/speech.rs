//! Spoken replies. The server synthesizes (Piper locally, or OpenAI / Gemini); this module plays the WAV through the
//! default output device with cpal, so it needs no browser permission and works while the window is hidden.
//!
//! Only one thing speaks at a time. Starting to listen, pressing Esc, or a newer reply silences the old one: every
//! playback carries a generation number and stops as soon as the current generation moves on.
use crate::AppState;
use cpal::traits::{DeviceTrait, StreamTrait};
use cpal::{FromSample, SizedSample};
use serde_json::json;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

#[derive(Default)]
pub struct Speaker {
    generation: AtomicU32,
    speaking: AtomicBool,
}

impl Speaker {
    pub fn is_speaking(&self) -> bool {
        self.speaking.load(Ordering::SeqCst)
    }
}

fn emit(app: &AppHandle, phase: &str, extra: serde_json::Value) {
    let mut payload = json!({ "phase": phase });
    if let (Some(o), Some(e)) = (payload.as_object_mut(), extra.as_object()) {
        for (k, v) in e {
            o.insert(k.clone(), v.clone());
        }
    }
    let _ = app.emit("voice-state", payload);
}

/// Silence whatever is being said (or about to be said).
pub fn stop(app: &AppHandle) {
    let sp = &app.state::<AppState>().speaker;
    sp.generation.fetch_add(1, Ordering::SeqCst);
    if sp.speaking.swap(false, Ordering::SeqCst) {
        emit(app, "spoken", json!({}));
    }
}

/// The server's speech mode: "off", "voice" or "always". Unknown or unreachable counts as "off".
pub async fn mode(server: &crate::server_config::ServerConfig) -> String {
    crate::voice::fetch_json(server, "/api/v1/tts/config", Duration::from_millis(2000))
        .await
        .and_then(|v| v.get("mode").and_then(|m| m.as_str()).map(str::to_owned))
        .unwrap_or_else(|| "off".to_string())
}

/// Ask the server to synthesize `text`. `None` means there was nothing speakable in it (e.g. only code).
pub async fn fetch_speech(server: &crate::server_config::ServerConfig, text: &str) -> Result<Option<Vec<u8>>, String> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(90))
        .build()
        .map_err(|e| e.to_string())?;
    let mut req = client.post(server.url("/api/v1/tts/speak")).json(&json!({ "text": text }));
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|_| "Can't reach the Pacteus server to speak.".to_string())?;
    if resp.status() == reqwest::StatusCode::NO_CONTENT {
        return Ok(None);
    }
    if !resp.status().is_success() {
        return Err(crate::voice::error_text(resp, "Speech failed").await);
    }
    let bytes = resp.bytes().await.map_err(|_| "The speech download was interrupted.".to_string())?;
    Ok(Some(bytes.to_vec()))
}

/// Synthesize and play. A newer call, `stop()` or starting to listen ends this one early (that is not an error).
pub async fn speak(app: AppHandle, text: String) -> Result<(), String> {
    let sp = &app.state::<AppState>().speaker;
    let mine = sp.generation.fetch_add(1, Ordering::SeqCst) + 1;
    let server = crate::current_server(&app);
    let fetched = fetch_speech(&server, &text).await;
    let wav = match fetched {
        Ok(Some(w)) => w,
        Ok(None) => return Ok(()),
        Err(msg) => {
            if sp.generation.load(Ordering::SeqCst) == mine {
                emit(&app, "speech_error", json!({ "message": msg }));
            }
            return Err(msg);
        }
    };
    if sp.generation.load(Ordering::SeqCst) != mine {
        return Ok(()); // silenced while the voice was being made
    }
    let (samples, rate) = parse_wav(&wav)?;
    sp.speaking.store(true, Ordering::SeqCst);
    emit(&app, "speaking", json!({}));

    let a = app.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        let sp = &a.state::<AppState>().speaker;
        let device = a.state::<AppState>().voice.settings.lock().unwrap().output_device.clone();
        play(&samples, rate, &device, || sp.generation.load(Ordering::SeqCst) != mine)
    })
    .await
    .unwrap_or_else(|_| Err("The audio thread crashed.".to_string()));

    if sp.generation.load(Ordering::SeqCst) == mine {
        sp.speaking.store(false, Ordering::SeqCst);
        match &result {
            Ok(()) => emit(&app, "spoken", json!({})),
            Err(msg) => emit(&app, "speech_error", json!({ "message": msg })),
        }
    }
    result
}

// ------------------------------------------------------------------------------------------------ WAV + playback
/// 16-bit PCM WAV (mono or stereo) -> mono f32 samples and their rate.
pub fn parse_wav(b: &[u8]) -> Result<(Vec<f32>, u32), String> {
    let bad = || "The speech audio was in an unexpected format.".to_string();
    if b.len() < 12 || &b[0..4] != b"RIFF" || &b[8..12] != b"WAVE" {
        return Err(bad());
    }
    let (mut channels, mut rate, mut bits, mut format) = (0u16, 0u32, 0u16, 0u16);
    let mut data: Option<&[u8]> = None;
    let mut i = 12;
    while i + 8 <= b.len() {
        let id = &b[i..i + 4];
        let size = u32::from_le_bytes(b[i + 4..i + 8].try_into().unwrap()) as usize;
        let body_start = i + 8;
        let body_end = body_start.saturating_add(size).min(b.len()); // streamed WAVs may claim 0xFFFFFFFF
        if id == b"fmt " && body_end - body_start >= 16 {
            let f = &b[body_start..body_end];
            format = u16::from_le_bytes([f[0], f[1]]);
            channels = u16::from_le_bytes([f[2], f[3]]);
            rate = u32::from_le_bytes([f[4], f[5], f[6], f[7]]);
            bits = u16::from_le_bytes([f[14], f[15]]);
        } else if id == b"data" {
            data = Some(&b[body_start..body_end]);
            break;
        }
        i = body_start.saturating_add(size).saturating_add(size & 1);
    }
    if format != 1 || bits != 16 || !(1..=2).contains(&channels) || rate < 8000 {
        return Err(bad());
    }
    let data = data.ok_or_else(bad)?;
    let ch = channels as usize;
    let frames = data.len() / (2 * ch);
    let mut out = Vec::with_capacity(frames);
    for f in 0..frames {
        let mut sum = 0.0f32;
        for c in 0..ch {
            let o = (f * ch + c) * 2;
            sum += i16::from_le_bytes([data[o], data[o + 1]]) as f32 / 32768.0;
        }
        out.push(sum / ch as f32);
    }
    Ok((out, rate))
}

/// Linear-interpolation resampler (speech only; the output device rarely differs from 22/24 kHz by much).
pub fn resample(input: &[f32], from: u32, to: u32) -> Vec<f32> {
    if from == to || input.is_empty() {
        return input.to_vec();
    }
    let n = (input.len() as u64 * to as u64 / from as u64) as usize;
    let step = from as f64 / to as f64;
    (0..n)
        .map(|k| {
            let pos = k as f64 * step;
            let i = pos as usize;
            let frac = (pos - i as f64) as f32;
            let a = input[i.min(input.len() - 1)];
            let b = input[(i + 1).min(input.len() - 1)];
            a + (b - a) * frac
        })
        .collect()
}

fn build_out<T>(
    device: &cpal::Device,
    cfg: &cpal::StreamConfig,
    buf: Arc<Vec<f32>>,
    pos: Arc<AtomicUsize>,
) -> Result<cpal::Stream, cpal::BuildStreamError>
where
    T: SizedSample + FromSample<f32>,
{
    let channels = cfg.channels.max(1) as usize;
    device.build_output_stream(
        cfg,
        move |data: &mut [T], _| {
            for frame in data.chunks_mut(channels) {
                let i = pos.fetch_add(1, Ordering::Relaxed);
                let v = buf.get(i).copied().unwrap_or(0.0);
                for s in frame.iter_mut() {
                    *s = T::from_sample_(v);
                }
            }
        },
        |err| eprintln!("[speech] audio stream error: {err}"),
        None,
    )
}

/// Blocks until the clip has played or `cancelled()` turns true. The speaker is opened only for the clip's duration.
fn play(samples: &[f32], rate: u32, device_name: &str, cancelled: impl Fn() -> bool) -> Result<(), String> {
    let host = cpal::default_host();
    let device = crate::voice::pick_output(&host, device_name).ok_or_else(|| "No speakers found. Check your sound settings.".to_string())?;
    let supported = device
        .default_output_config()
        .map_err(|_| "The speakers could not be opened.".to_string())?;
    let format = supported.sample_format();
    let cfg: cpal::StreamConfig = supported.into();
    let buf = Arc::new(resample(samples, rate, cfg.sample_rate.0));
    let total = buf.len();
    let pos = Arc::new(AtomicUsize::new(0));
    let stream = match format {
        cpal::SampleFormat::F32 => build_out::<f32>(&device, &cfg, Arc::clone(&buf), Arc::clone(&pos)),
        cpal::SampleFormat::I16 => build_out::<i16>(&device, &cfg, Arc::clone(&buf), Arc::clone(&pos)),
        cpal::SampleFormat::U16 => build_out::<u16>(&device, &cfg, Arc::clone(&buf), Arc::clone(&pos)),
        cpal::SampleFormat::I32 => build_out::<i32>(&device, &cfg, Arc::clone(&buf), Arc::clone(&pos)),
        other => return Err(format!("Unsupported speaker format ({other:?}).")),
    }
    .map_err(|_| "The speakers could not be opened. Is another app using them?".to_string())?;
    stream.play().map_err(|_| "The speakers could not be started.".to_string())?;

    loop {
        if cancelled() {
            return Ok(()); // dropping the stream closes the device straight away
        }
        if pos.load(Ordering::Relaxed) >= total {
            break;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    std::thread::sleep(Duration::from_millis(150)); // let the device drain its last buffer
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::voice::tests::{cfg, serve_bytes};

    fn wav(samples: &[i16], rate: u32, channels: u16) -> Vec<u8> {
        let mut w = crate::voice::encode_wav(samples, rate);
        if channels == 2 {
            w[22] = 2;
        }
        w
    }

    #[test]
    fn parses_mono_pcm16_and_rate() {
        let (s, r) = parse_wav(&wav(&[0, 16384, -16384, 32767], 22_050, 1)).unwrap();
        assert_eq!(r, 22_050);
        assert_eq!(s.len(), 4);
        assert!((s[1] - 0.5).abs() < 1e-3 && (s[2] + 0.5).abs() < 1e-3);
    }

    #[test]
    fn stereo_is_averaged_to_mono() {
        let (s, _) = parse_wav(&wav(&[16384, -16384, 8192, 8192], 24_000, 2)).unwrap();
        assert_eq!(s.len(), 2);
        assert!(s[0].abs() < 1e-3 && (s[1] - 0.25).abs() < 1e-3);
    }

    #[test]
    fn skips_extra_chunks_and_rejects_garbage() {
        let mut w = wav(&[1000, 2000], 16_000, 1);
        let extra: Vec<u8> = [b"LIST".as_slice(), &4u32.to_le_bytes(), b"abcd"].concat();
        w.splice(36..36, extra); // between fmt and data
        let (s, _) = parse_wav(&w).unwrap();
        assert_eq!(s.len(), 2);
        assert!(parse_wav(b"not a wav file at all").is_err());
        let mut f = wav(&[1, 2], 16_000, 1);
        f[34] = 8; // 8-bit
        assert!(parse_wav(&f).is_err());
    }

    #[test]
    fn data_chunk_with_a_streamed_size_is_clamped() {
        let mut w = wav(&[5, 6, 7], 16_000, 1);
        w[40..44].copy_from_slice(&u32::MAX.to_le_bytes());
        assert_eq!(parse_wav(&w).unwrap().0.len(), 3);
    }

    #[test]
    fn resampling_changes_length_by_the_rate_ratio() {
        let x: Vec<f32> = (0..22_050).map(|i| (i as f32 / 30.0).sin()).collect();
        assert!((resample(&x, 22_050, 48_000).len() as i64 - 48_000).abs() <= 1);
        assert_eq!(resample(&x, 22_050, 22_050).len(), x.len());
        assert!(resample(&[], 1, 2).is_empty());
    }

    #[tokio::test]
    async fn fetch_posts_the_text_with_the_token_and_returns_the_wav() {
        let body = wav(&[1, 2, 3], 22_050, 1);
        let (base, h) = serve_bytes("200 OK", "audio/wav", body.clone());
        let got = fetch_speech(&cfg(&base), "Good morning").await.unwrap().unwrap();
        assert_eq!(got, body);
        let req = h.join().unwrap();
        assert!(req.starts_with("POST /api/v1/tts/speak"));
        assert!(req.to_lowercase().contains("authorization: bearer tok123"));
        assert!(req.contains("Good morning"));
    }

    #[tokio::test]
    async fn nothing_speakable_is_none_and_errors_use_the_servers_words() {
        let (base, _h) = serve_bytes("204 No Content", "audio/wav", vec![]);
        assert!(fetch_speech(&cfg(&base), "```code```").await.unwrap().is_none());
        let (base, _h) = serve_bytes(
            "412 Precondition Failed",
            "application/json",
            br#"{"detail":"The voice 'x' is not downloaded yet."}"#.to_vec(),
        );
        assert!(fetch_speech(&cfg(&base), "hi").await.unwrap_err().contains("not downloaded"));
        assert!(fetch_speech(&cfg("http://127.0.0.1:9"), "hi").await.unwrap_err().contains("Can't reach"));
    }

    #[tokio::test]
    async fn mode_defaults_to_off_when_the_server_is_unreachable() {
        assert_eq!(mode(&cfg("http://127.0.0.1:9")).await, "off");
        let (base, _h) = serve_bytes("200 OK", "application/json", br#"{"mode":"always"}"#.to_vec());
        assert_eq!(mode(&cfg(&base)).await, "always");
    }
}
