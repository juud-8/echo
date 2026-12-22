//! Echo: the microphone for Live mode, through WASAPI (shared mode, the
//! default capture device), with echo cancellation against what the PC's
//! speakers play (see `Aec`); sent as the protocol carries, PCM16 mono 24 kHz. Opened only while
//! Live mode is on; Windows shows its microphone-in-use icon meanwhile.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread::JoinHandle;
use std::time::Duration;

use freefall_client_core::backend::Microphone;
use windows::Win32::Media::Audio::{
    AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
    AUDCLNT_STREAMFLAGS_LOOPBACK, AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, IAudioCaptureClient, IAudioClient,
    IMMDeviceEnumerator, MMDeviceEnumerator, WAVE_FORMAT_PCM, WAVEFORMATEX, eCapture, eConsole, eRender,
};
use windows::Win32::System::Com::{CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoUninitialize};

pub const RATE: u32 = 24_000;

#[derive(Default)]
pub struct WinMic {
    speaker: Option<super::speaker::Speaker>,
    rx: Option<Receiver<Vec<u8>>>,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl WinMic {
    pub fn new() -> WinMic {
        WinMic::default()
    }
}

impl Microphone for WinMic {
    fn start(&mut self) -> Result<(), String> {
        if self.thread.is_some() {
            return Ok(());
        }
        let (tx, rx) = channel();
        let (ready_tx, ready_rx) = channel();
        self.stop = Arc::new(AtomicBool::new(false));
        let stop = self.stop.clone();
        let thread = std::thread::Builder::new()
            .name("freefall-mic".into())
            .spawn(move || {
                // SAFETY: COM on this thread only; every pointer stays in capture().
                let r = unsafe { capture(&tx, &stop, &ready_tx) };
                if let Err(e) = r {
                    let _ = ready_tx.send(Err(e));
                }
            })
            .map_err(|e| format!("microphone: no thread ({e})"))?;
        match ready_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(())) => {
                self.rx = Some(rx);
                self.thread = Some(thread);
                Ok(())
            }
            Ok(Err(e)) => {
                let _ = thread.join();
                Err(e)
            }
            Err(_) => {
                self.stop.store(true, Ordering::Relaxed);
                Err("the microphone did not start".into())
            }
        }
    }

    fn read(&mut self) -> Vec<u8> {
        let mut out = Vec::new();
        if let Some(rx) = &self.rx {
            while let Ok(chunk) = rx.try_recv() {
                out.extend_from_slice(&chunk);
            }
        }
        out
    }

    fn play_voice(&mut self, pcm: &[u8]) {
        if self.speaker.is_none() {
            self.speaker = super::speaker::Speaker::start();
        }
        if let Some(s) = &self.speaker {
            s.play(pcm);
        }
    }

    fn flush_voice(&mut self) {
        if let Some(s) = &self.speaker {
            s.flush();
        }
    }

    fn stop(&mut self) {
        self.speaker = None;
        self.stop.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
        self.rx = None;
    }
}

impl Drop for WinMic {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Opens a shared-mode PCM16 mono stream at `rate` on `device`'s endpoint
/// (`loopback`: what the PC plays on its default speakers).
unsafe fn open_stream(
    devices: &IMMDeviceEnumerator,
    loopback: bool,
    rate: u32,
) -> Result<(IAudioClient, IAudioCaptureClient), String> {
    unsafe {
        let device = devices
            .GetDefaultAudioEndpoint(if loopback { eRender } else { eCapture }, eConsole)
            .map_err(|_| if loopback { "no speakers".to_string() } else { "no microphone is connected".to_string() })?;
        let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(|e| format!("microphone: {e}"))?;
        let format = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_PCM as u16,
            nChannels: 1,
            nSamplesPerSec: rate,
            nAvgBytesPerSec: rate * 2,
            nBlockAlign: 2,
            wBitsPerSample: 16,
            cbSize: 0,
        };
        let flags = AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
            | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
            | if loopback { AUDCLNT_STREAMFLAGS_LOOPBACK } else { 0 };
        client
            .Initialize(AUDCLNT_SHAREMODE_SHARED, flags, 1_000_000, 0, &format, None)
            .map_err(|e| format!("microphone: {e}"))?;
        let reader: IAudioCaptureClient = client.GetService().map_err(|e| format!("microphone: {e}"))?;
        Ok((client, reader))
    }
}

/// Every packet waiting on `reader`, appended to `out` as samples.
unsafe fn drain(reader: &IAudioCaptureClient, out: &mut std::collections::VecDeque<i16>) -> Result<bool, String> {
    unsafe {
        let mut got = false;
        while reader.GetNextPacketSize().map_err(|e| format!("microphone: {e}"))? > 0 {
            let mut data = std::ptr::null_mut();
            let (mut frames, mut flags) = (0u32, 0u32);
            reader
                .GetBuffer(&mut data, &mut frames, &mut flags, None, None)
                .map_err(|e| format!("microphone: {e}"))?;
            if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0 || data.is_null() {
                out.extend(std::iter::repeat_n(0i16, frames as usize));
            } else {
                let s = std::slice::from_raw_parts(data as *const i16, frames as usize);
                out.extend(s.iter().copied());
            }
            let _ = reader.ReleaseBuffer(frames);
            got = true;
        }
        Ok(got)
    }
}

/// Echo cancellation: the PC's own sound (videos, music, Echo's voice) is
/// taken out of the microphone, so Echo hears the person, not the speakers.
/// Runs at 48 kHz in 10 ms frames, then halves to the 24 kHz Echo sends.
struct Aec {
    apm: sonora::AudioProcessing,
    mic: std::collections::VecDeque<i16>,
    spk: std::collections::VecDeque<i16>,
    last_spk: std::time::Instant,
    half: Halfband,
}

const AEC_RATE: u32 = 48_000;
const FRAME: usize = 480; // 10 ms at 48 kHz

impl Aec {
    fn new() -> Aec {
        let config = sonora::Config {
            echo_canceller: Some(sonora::config::EchoCanceller::default()),
            ..Default::default()
        };
        let apm = sonora::AudioProcessing::builder()
            .config(config)
            .capture_config(sonora::StreamConfig::new(AEC_RATE, 1))
            .render_config(sonora::StreamConfig::new(AEC_RATE, 1))
            .build();
        Aec {
            apm,
            mic: Default::default(),
            spk: Default::default(),
            last_spk: std::time::Instant::now(),
            half: Halfband::default(),
        }
    }

    /// Cleaned 24 kHz PCM16 bytes for every full mic frame that can go.
    fn run(&mut self) -> Vec<u8> {
        // The speakers' copy arrives a little ahead of what the mic hears;
        // keep at most 250 ms of it (the canceller finds the delay itself).
        while self.spk.len() > AEC_RATE as usize / 4 {
            self.spk.pop_front();
        }
        let mut out = Vec::new();
        let (mut cap, mut clean, mut far) = (vec![0i16; FRAME], vec![0i16; FRAME], vec![0i16; FRAME]);
        while self.mic.len() >= FRAME {
            let idle = self.last_spk.elapsed() > Duration::from_millis(80);
            if self.spk.len() >= FRAME {
                for v in far.iter_mut() {
                    *v = self.spk.pop_front().unwrap_or(0);
                }
            } else if idle || self.mic.len() >= FRAME * 10 {
                // Nothing playing (or the speakers fell behind): silence.
                far.iter_mut().for_each(|v| *v = 0);
            } else {
                break; // wait for the speakers' frame (at most ~100 ms)
            }
            for v in cap.iter_mut() {
                *v = self.mic.pop_front().unwrap_or(0);
            }
            let _ = self.apm.process_render_i16(&far, &mut far.clone());
            if self.apm.process_capture_i16(&cap, &mut clean).is_err() {
                clean.copy_from_slice(&cap);
            }
            for s in self.half.down(&clean) {
                out.extend_from_slice(&s.to_le_bytes());
            }
        }
        out
    }
}

/// 48 kHz -> 24 kHz: a 23-tap windowed-sinc low-pass, every other sample.
#[derive(Default)]
struct Halfband {
    hist: Vec<f32>,
}

/// h[n] = sinc((n-11)/2) * Blackman(n), scaled to a DC gain of 0.5 (x2 below).
const HB: [f32; 23] = [
    0.0, 0.0, 0.0006, 0.0, -0.0036, 0.0, 0.0132, 0.0, -0.039, 0.0, 0.1539, 0.25, 0.1539, 0.0, -0.039, 0.0,
    0.0132, 0.0, -0.0036, 0.0, 0.0006, 0.0, 0.0,
];

impl Halfband {
    fn down(&mut self, x: &[i16]) -> Vec<i16> {
        if self.hist.is_empty() {
            self.hist = vec![0.0; HB.len() - 1];
        }
        let mut buf = std::mem::take(&mut self.hist);
        buf.extend(x.iter().map(|&v| v as f32));
        let n = HB.len();
        let mut out = Vec::with_capacity(x.len() / 2);
        let mut i = 0;
        while i + n <= buf.len() {
            let acc: f32 = HB.iter().zip(&buf[i..i + n]).map(|(h, v)| h * v).sum();
            out.push((acc * 2.0).clamp(-32768.0, 32767.0) as i16);
            i += 2;
        }
        self.hist = buf[i..].to_vec();
        out
    }
}

unsafe fn capture(tx: &Sender<Vec<u8>>, stop: &AtomicBool, ready: &Sender<Result<(), String>>) -> Result<(), String> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let r = (|| {
            let devices: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(|e| format!("microphone: {e}"))?;
            // ECHO_AEC=0 turns the echo cancellation off (raw microphone).
            let want_aec = std::env::var("ECHO_AEC").map(|v| v != "0").unwrap_or(true);
            let speakers = if want_aec { open_stream(&devices, true, AEC_RATE).ok() } else { None };
            let rate = if speakers.is_some() { AEC_RATE } else { RATE };
            let (client, reader) = open_stream(&devices, false, rate)?;
            let mut aec = speakers.as_ref().map(|_| Aec::new());
            if let Some((sc, _)) = &speakers {
                let _ = sc.Start(); // no copy of the speakers: the microphone still works
            }
            client.Start().map_err(|e| format!("microphone: {e}"))?;
            let _ = ready.send(Ok(()));
            let mut raw = std::collections::VecDeque::new();
            while !stop.load(Ordering::Relaxed) {
                std::thread::sleep(Duration::from_millis(10));
                let chunk = match (&mut aec, &speakers) {
                    (Some(a), Some((_, sr))) => {
                        // The headset can go away while the microphone stays: carry on without its copy.
                        if matches!(drain(sr, &mut a.spk), Ok(true)) {
                            a.last_spk = std::time::Instant::now();
                        }
                        drain(&reader, &mut a.mic)?;
                        a.run()
                    }
                    _ => {
                        drain(&reader, &mut raw)?;
                        raw.drain(..).flat_map(|s: i16| s.to_le_bytes()).collect()
                    }
                };
                if !chunk.is_empty() && tx.send(chunk).is_err() {
                    break;
                }
            }
            if let Some((sc, _)) = &speakers {
                let _ = sc.Stop();
            }
            let _ = client.Stop();
            Ok(())
        })();
        CoUninitialize();
        r
    }
}

/// Echo, for tests: a "microphone" that plays a WAV file (PCM16 mono 24 kHz)
/// in real time, then silence, so Live mode can be timed with the same
/// spoken request every run. Set ECHO_MIC_WAV to the file's path.
pub struct WavMic {
    pcm: Vec<u8>,
    started: Option<std::time::Instant>,
    sent: usize,
}

impl WavMic {
    pub fn open(path: &str) -> Result<WavMic, String> {
        let bytes = std::fs::read(path).map_err(|e| format!("ECHO_MIC_WAV: {e}"))?;
        let fmt = bytes
            .windows(4)
            .position(|w| w == b"fmt ")
            .ok_or("ECHO_MIC_WAV: not a WAV file")?;
        let (channels, rate, bits) = (
            u16::from_le_bytes([bytes[fmt + 10], bytes[fmt + 11]]),
            u32::from_le_bytes([bytes[fmt + 12], bytes[fmt + 13], bytes[fmt + 14], bytes[fmt + 15]]),
            u16::from_le_bytes([bytes[fmt + 22], bytes[fmt + 23]]),
        );
        if (channels, rate, bits) != (1, RATE, 16) {
            return Err(format!(
                "ECHO_MIC_WAV must be 16-bit mono 24 kHz, not {bits}-bit {channels} ch {rate} Hz"
            ));
        }
        let data = bytes
            .windows(4)
            .position(|w| w == b"data")
            .ok_or("ECHO_MIC_WAV: no data")?
            + 8;
        Ok(WavMic {
            pcm: bytes[data..].to_vec(),
            started: None,
            sent: 0,
        })
    }
}

impl Microphone for WavMic {
    fn start(&mut self) -> Result<(), String> {
        self.started = Some(std::time::Instant::now());
        Ok(())
    }
    fn read(&mut self) -> Vec<u8> {
        let Some(t) = self.started else { return Vec::new() };
        let due = (t.elapsed().as_secs_f64() * RATE as f64) as usize * 2;
        let out: Vec<u8> = (self.sent..due)
            .map(|i| self.pcm.get(i).copied().unwrap_or(0))
            .collect();
        self.sent = due.max(self.sent);
        out
    }
    fn stop(&mut self) {
        self.started = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Manual: opens the real microphone for 2 s and prints how much came
    /// and how loud it was. cargo test -p freefall-windows mic -- --ignored --nocapture
    #[test]
    #[ignore]
    fn print_two_seconds_of_the_microphone() {
        let mut m = WinMic::new();
        m.start().unwrap();
        std::thread::sleep(Duration::from_secs(2));
        let pcm = m.read();
        m.stop();
        let samples: Vec<i16> = pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])).collect();
        let peak = samples.iter().map(|s| s.unsigned_abs()).max().unwrap_or(0);
        let rms = (samples.iter().map(|&s| (s as f64).powi(2)).sum::<f64>() / samples.len().max(1) as f64).sqrt();
        eprintln!(
            "{} samples ({:.2} s at 24 kHz), peak {peak}, rms {rms:.0}",
            samples.len(),
            samples.len() as f64 / RATE as f64
        );
        assert!(samples.len() as u32 > RATE);
    }

    /// Manual: plays ECHO_AEC_TEST_WAV (PCM16 mono 24 kHz) on the speakers
    /// while recording, once with echo cancellation and once without, and
    /// writes both next to it (-aec.raw / -raw.raw).
    /// cargo test -p freefall-windows aec_ -- --ignored --nocapture
    #[test]
    #[ignore]
    fn aec_records_the_speakers_with_and_without() {
        let path = std::env::var("ECHO_AEC_TEST_WAV").unwrap();
        let wav = std::fs::read(&path).unwrap();
        let pcm = &wav[44..];
        for (mode, on) in [("raw", "0"), ("aec", "1")] {
            // SAFETY: tests run this one at a time (--test-threads=1).
            unsafe { std::env::set_var("ECHO_AEC", on) };
            let mut m = WinMic::new();
            m.start().unwrap();
            std::thread::sleep(Duration::from_millis(1500)); // let the canceller settle
            let _ = m.read();
            let spk = super::super::speaker::Speaker::start().unwrap();
            spk.play(pcm);
            let secs = pcm.len() as f64 / (RATE as f64 * 2.0) + 1.5;
            std::thread::sleep(Duration::from_secs_f64(secs));
            let got = m.read();
            m.stop();
            drop(spk);
            let rms = {
                let v: Vec<i16> = got.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])).collect();
                (v.iter().map(|&s| (s as f64).powi(2)).sum::<f64>() / v.len().max(1) as f64).sqrt()
            };
            eprintln!("{mode}: {:.2} s, rms {rms:.0}", got.len() as f64 / (RATE as f64 * 2.0));
            std::fs::write(format!("{path}-{mode}.raw"), &got).unwrap();
            std::thread::sleep(Duration::from_millis(800));
        }
    }

    fn read_wav48(path: &str) -> Vec<i16> {
        let b = std::fs::read(path).unwrap();
        let v: Vec<i16> = b[44..].chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        // 24 -> 48 kHz, linear
        let mut o = Vec::with_capacity(v.len() * 2);
        for w in v.windows(2) {
            o.push(w[0]);
            o.push(((w[0] as i32 + w[1] as i32) / 2) as i16);
        }
        o
    }

    /// Manual, no devices: a simulated room. The speakers play ECHO_AEC_FAR
    /// (a command from a "video"), the mic hears it 45 ms later through a
    /// small reverb, plus ECHO_AEC_NEAR (the person) starting 2 s after it.
    /// Writes out-far.raw (video only) and out-both.raw (24 kHz) beside FAR.
    #[test]
    #[ignore]
    fn aec_removes_a_simulated_room_echo() {
        let far = read_wav48(&std::env::var("ECHO_AEC_FAR").unwrap());
        let near = read_wav48(&std::env::var("ECHO_AEC_NEAR").unwrap());
        let room = |x: &[i16], i: usize| -> f32 {
            let tap = |d: usize, g: f32| if i >= d && i - d < x.len() { x[i - d] as f32 * g } else { 0.0 };
            tap(2160, 0.45) + tap(2640, 0.2) + tap(3600, -0.12) + tap(6000, 0.06)
        };
        for (name, with_near) in [("far", false), ("both", true)] {
            let n = far.len() + 48_000 * 4;
            let mut aec = Aec::new();
            let mut out = Vec::new();
            let mut seed = 1u32;
            for f in 0..n / FRAME {
                for j in 0..FRAME {
                    let i = f * FRAME + j;
                    aec.spk.push_back(*far.get(i).unwrap_or(&0));
                    seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                    let noise = ((seed >> 16) as f32 / 65536.0 - 0.5) * 60.0;
                    let ni = i as i64 - 96_000;
                    let nv = if with_near && ni >= 0 { *near.get(ni as usize).unwrap_or(&0) as f32 * 0.8 } else { 0.0 };
                    aec.mic.push_back((room(&far, i) + nv + noise).clamp(-32768.0, 32767.0) as i16);
                }
                aec.last_spk = std::time::Instant::now();
                out.extend(aec.run());
            }
            let v: Vec<i16> = out.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])).collect();
            let rms = |a: &[i16]| (a.iter().map(|&s| (s as f64).powi(2)).sum::<f64>() / a.len().max(1) as f64).sqrt();
            // compare against the echo alone, in 24 kHz terms (second half: canceller converged)
            let echo: Vec<i16> = (0..n).step_by(2).map(|i| room(&far, i) as i16).collect();
            let h = v.len() / 2;
            eprintln!("{name}: echo rms {:.0} -> out rms {:.0} (2nd half)", rms(&echo[h..]), rms(&v[h..]));
            let p = std::env::var("ECHO_AEC_FAR").unwrap();
            std::fs::write(format!("{p}-out-{name}.raw"), &out).unwrap();
        }
    }
}
