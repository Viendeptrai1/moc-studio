use crate::{
    library::{NotifyFn, SharedCatalog},
    store,
};
use rand::seq::IndexedRandom;
use rodio::{Decoder, OutputStream, OutputStreamBuilder, Sink, Source};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use std::{
    fs::File,
    path::PathBuf,
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

const IDLE_STREAM_TIMEOUT: Duration = Duration::from_secs(15);
const PREFS_DEBOUNCE: Duration = Duration::from_millis(400);

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Playback {
    pub path: Option<String>,
    pub playing: bool,
    pub position: f64,
    pub duration: f64,
    pub volume: f32,
    pub shuffle: bool,
    pub repeat: String,
    pub error: Option<String>,
}

impl Default for Playback {
    fn default() -> Self {
        Self {
            path: None,
            playing: false,
            position: 0.,
            duration: 0.,
            volume: 0.7,
            shuffle: false,
            repeat: "off".into(),
            error: None,
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
struct PlaybackPrefs {
    volume: f32,
    shuffle: bool,
    repeat: String,
}

impl Default for PlaybackPrefs {
    fn default() -> Self {
        Self {
            volume: 0.7,
            shuffle: false,
            repeat: "off".into(),
        }
    }
}

#[derive(Deserialize)]
pub struct Action {
    pub kind: String,
    pub path: Option<String>,
    pub value: Option<f64>,
}

pub struct Request {
    pub action: Action,
    pub reply: mpsc::Sender<Result<(), String>>,
}

pub type SharedPlayback = Arc<Mutex<Playback>>;

struct Player {
    stream: Option<OutputStream>,
    sink: Option<Sink>,
    state: Playback,
    db: Connection,
    catalog: SharedCatalog,
    paused_since: Option<Instant>,
    prefs_dirty_at: Option<Instant>,
}

impl Player {
    fn save_prefs(&mut self) -> Result<(), String> {
        let prefs = PlaybackPrefs {
            volume: self.state.volume,
            shuffle: self.state.shuffle,
            repeat: self.state.repeat.clone(),
        };
        let json = serde_json::to_string(&prefs).map_err(|e| e.to_string())?;
        store::set(&self.db, "playback", &json)?;
        self.prefs_dirty_at = None;
        Ok(())
    }

    fn flush_prefs_if_due(&mut self, force: bool) {
        if let Some(at) = self.prefs_dirty_at {
            if force || at.elapsed() >= PREFS_DEBOUNCE {
                let _ = self.save_prefs();
            }
        }
    }

    fn release_audio_device(&mut self) {
        self.tick();
        if let Some(old) = self.sink.take() {
            old.stop();
        }
        self.stream = None;
        self.paused_since = None;
    }

    fn tick(&mut self) {
        if let Some(s) = &self.sink {
            self.state.position = s.get_pos().as_secs_f64();
            self.state.playing = !s.is_paused() && !s.empty();
        } else {
            self.state.playing = false;
        }
    }

    fn load(&mut self, path: String, play: bool, seek_to: f64) -> Result<(), String> {
        // Probe before stopping the current track, then swap exactly one sink.
        let file = File::open(&path)
            .map_err(|e| format!("Không mở được file. File có thể đã bị xóa: {e}"))?;
        let decoder = Decoder::try_from(file)
            .map_err(|e| format!("File lỗi hoặc định dạng chưa được hỗ trợ: {e}"))?;
        let duration = decoder
            .total_duration()
            .map(|d| d.as_secs_f64())
            .unwrap_or_else(|| {
                self.catalog
                    .lock()
                    .unwrap()
                    .tracks
                    .iter()
                    .find(|t| t.path == path)
                    .map(|t| t.duration)
                    .unwrap_or(0.)
            });
        if self.stream.is_none() {
            self.stream = Some(
                OutputStreamBuilder::open_default_stream()
                    .map_err(|e| format!("Không mở được thiết bị âm thanh: {e}"))?,
            );
        }
        if let Some(old) = self.sink.take() {
            old.stop();
        }
        let sink = Sink::connect_new(self.stream.as_ref().unwrap().mixer());
        sink.pause();
        sink.set_volume(self.state.volume);
        sink.append(decoder);
        self.state.path = Some(path);
        self.state.duration = duration;
        self.state.position = 0.;
        self.state.playing = false;
        self.state.error = None;
        self.sink = Some(sink);
        if seek_to > 0. && (duration == 0. || seek_to < duration - 1.) {
            self.seek(seek_to)?;
        }
        if play {
            self.sink.as_ref().unwrap().play();
            self.state.playing = true;
            self.paused_since = None;
        } else {
            self.paused_since = Some(Instant::now());
        }
        Ok(())
    }

    fn seek(&mut self, seconds: f64) -> Result<(), String> {
        if !seconds.is_finite() {
            return Err("Vị trí tua không hợp lệ.".into());
        }
        let max = if self.state.duration > 0. {
            (self.state.duration - 0.05).max(0.)
        } else {
            seconds.max(0.)
        };
        let target = seconds.clamp(0., max);
        if let Some(s) = &self.sink {
            s.try_seek(Duration::from_secs_f64(target))
                .map_err(|e| format!("Không tua được file này: {e}"))?;
            self.state.position = s.get_pos().as_secs_f64();
        } else {
            self.state.position = target;
        }
        Ok(())
    }

    fn next(&mut self, back: bool, automatic: bool) -> Result<(), String> {
        let tracks: Vec<String> = self
            .catalog
            .lock()
            .unwrap()
            .tracks
            .iter()
            .filter(|t| !t.missing)
            .map(|t| t.path.clone())
            .collect();
        if tracks.is_empty() {
            self.state.playing = false;
            return Ok(());
        }
        if automatic && self.state.repeat == "one" {
            if let Some(p) = self.state.path.clone() {
                return self.load(p, true, 0.);
            }
        }
        let index = self
            .state
            .path
            .as_ref()
            .and_then(|p| tracks.iter().position(|t| t == p));
        let path = if self.state.shuffle && tracks.len() > 1 {
            tracks
                .iter()
                .filter(|p| Some(*p) != self.state.path.as_ref())
                .collect::<Vec<_>>()
                .choose(&mut rand::rng())
                .map(|s| (*s).clone())
        } else if back {
            Some(tracks[index.map(|i| if i == 0 { tracks.len() - 1 } else { i - 1 }).unwrap_or(0)].clone())
        } else {
            match index {
                Some(i) if i + 1 < tracks.len() => Some(tracks[i + 1].clone()),
                Some(_) if automatic && self.state.repeat == "off" => None,
                _ => Some(tracks[0].clone()),
            }
        };
        if let Some(p) = path {
            self.load(p, true, 0.)
        } else {
            self.state.playing = false;
            self.release_audio_device();
            Ok(())
        }
    }

    fn action(&mut self, a: Action) -> Result<(), String> {
        self.tick();
        match a.kind.as_str() {
            "play" => {
                let p = a
                    .path
                    .or_else(|| self.state.path.clone())
                    .or_else(|| {
                        self.catalog
                            .lock()
                            .unwrap()
                            .tracks
                            .iter()
                            .find(|t| !t.missing)
                            .map(|t| t.path.clone())
                    })
                    .ok_or("Thêm nhạc vào file_mp3 để bắt đầu nghe.")?;
                self.load(p, true, 0.)?;
            }
            "toggle" => {
                if let Some(s) = &self.sink {
                    if s.is_paused() {
                        s.play();
                        self.paused_since = None;
                    } else {
                        s.pause();
                        self.paused_since = Some(Instant::now());
                    }
                } else if let Some(p) = self.state.path.clone() {
                    // Seamless resume after idle CoreAudio sleep within the current session
                    let resume_pos = self.state.position;
                    self.load(p, true, resume_pos)?;
                } else {
                    let p = self
                        .catalog
                        .lock()
                        .unwrap()
                        .tracks
                        .iter()
                        .find(|t| !t.missing)
                        .map(|t| t.path.clone())
                        .ok_or("Chưa có nhạc. Thêm file vào file_mp3 nhé.")?;
                    self.load(p, true, 0.)?;
                }
            }
            "pause" => {
                if let Some(s) = &self.sink {
                    s.pause();
                    self.paused_since = Some(Instant::now());
                }
            }
            "stop" => {
                self.release_audio_device();
                self.flush_prefs_if_due(true);
            }
            "seek" => self.seek(a.value.unwrap_or(0.))?,
            "skip" => self.seek(self.state.position + a.value.unwrap_or(0.))?,
            "volume" => {
                let v = a.value.unwrap_or(0.7);
                if !v.is_finite() {
                    return Err("Âm lượng không hợp lệ".into());
                }
                self.state.volume = v.clamp(0., 1.) as f32;
                if let Some(s) = &self.sink {
                    s.set_volume(self.state.volume);
                }
                self.prefs_dirty_at = Some(Instant::now());
            }
            "next" => self.next(false, false)?,
            "previous" => {
                if self.state.position > 3. {
                    self.seek(0.)?;
                } else {
                    self.next(true, false)?;
                }
            }
            "shuffle" => {
                self.state.shuffle = !self.state.shuffle;
                self.save_prefs()?;
            }
            "repeat" => {
                self.state.repeat = match self.state.repeat.as_str() {
                    "off" => "all",
                    "all" => "one",
                    _ => "off",
                }
                .into();
                self.save_prefs()?;
            }
            "dismiss" => self.state.error = None,
            _ => return Err("Lệnh không được hỗ trợ".into()),
        }
        self.tick();
        Ok(())
    }
}

pub fn start(
    root: PathBuf,
    catalog: SharedCatalog,
    notify: NotifyFn,
) -> Result<(SharedPlayback, mpsc::Sender<Request>), String> {
    let db = store::connect(&root)?;
    let prefs: PlaybackPrefs = store::setting(&db, "playback")
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let initial = Playback {
        volume: prefs.volume.clamp(0., 1.),
        shuffle: prefs.shuffle,
        repeat: prefs.repeat,
        ..Default::default()
    };
    let shared = Arc::new(Mutex::new(initial.clone()));
    let out = shared.clone();
    let (tx, rx) = mpsc::channel::<Request>();

    thread::spawn(move || {
        let mut p = Player {
            stream: None,
            sink: None,
            state: initial,
            db,
            catalog,
            paused_since: None,
            prefs_dirty_at: None,
        };
        loop {
            // Adaptive wakeup: block completely with 0 wakeups/sec when idle and CoreAudio is closed.
            let recv_res = if p.state.playing {
                rx.recv_timeout(Duration::from_millis(100))
            } else if p.prefs_dirty_at.is_some() {
                rx.recv_timeout(Duration::from_millis(200))
            } else if p.stream.is_some() {
                rx.recv_timeout(Duration::from_millis(500))
            } else {
                rx.recv().map_err(|_| mpsc::RecvTimeoutError::Disconnected)
            };

            let mut state_changed = false;
            match recv_res {
                Ok(req) => {
                    let result = p.action(req.action);
                    if let Err(e) = &result {
                        p.state.error = Some(e.clone());
                    }
                    *out.lock().unwrap() = p.state.clone();
                    let _ = req.reply.send(result);
                    state_changed = true;
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    p.flush_prefs_if_due(true);
                    break;
                }
            }

            let was_playing = p.state.playing;
            p.tick();
            if was_playing && p.sink.as_ref().is_some_and(|s| s.empty()) {
                p.state.position = 0.;
                p.sink = None;
                if let Err(e) = p.next(false, true) {
                    p.state.error = Some(e);
                    p.state.playing = false;
                }
                state_changed = true;
            }

            // Release macOS CoreAudio OutputStream after 15s paused to save battery.
            if !p.state.playing && p.stream.is_some() {
                let since = p.paused_since.get_or_insert_with(Instant::now);
                if since.elapsed() >= IDLE_STREAM_TIMEOUT {
                    p.release_audio_device();
                }
            }

            p.flush_prefs_if_due(false);
            *out.lock().unwrap() = p.state.clone();
            if state_changed {
                notify();
            }
        }
    });
    Ok((shared, tx))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::library::{Catalog, Track};

    fn fixture() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../.local/test-fixtures/long-vbr.mp3")
    }

    #[test]
    fn long_vbr_decoder_seeks_forward_and_backward() {
        let file = fixture();
        if !file.exists() {
            panic!("Generate fixtures first: npm run fixtures");
        }
        let mut decoder = Decoder::try_from(File::open(file).unwrap()).unwrap();
        let duration = decoder.total_duration().unwrap().as_secs_f64();
        assert!((duration - 3900.).abs() < 1., "duration={duration}");
        for seconds in [3615., 123., 3890., 0., 1850., 3601.] {
            let started = Instant::now();
            decoder
                .try_seek(Duration::from_secs_f64(seconds))
                .unwrap();
            let samples: Vec<f32> = decoder.by_ref().take(16000).collect();
            assert_eq!(samples.len(), 16000);
            assert!(samples.iter().all(|s| s.is_finite()));
            assert!(
                samples.iter().any(|s| s.abs() > 0.001),
                "silent decode at {seconds}"
            );
            eprintln!("VBR seek {seconds}s: {:?}", started.elapsed());
        }
    }

    #[test]
    #[ignore = "Uses the real macOS audio device; run explicitly with --ignored"]
    fn real_output_seek_pause_volume_and_idle_release() {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../.local/audio-test");
        let path = fixture()
            .canonicalize()
            .unwrap()
            .to_string_lossy()
            .into_owned();
        let db = store::connect(&root).unwrap();
        let catalog = Arc::new(Mutex::new(Catalog {
            tracks: vec![Track {
                path: path.clone(),
                title: "test".into(),
                artist: "".into(),
                format: "MP3".into(),
                duration: 3900.,
                missing: false,
                error: None,
            }],
            ..Default::default()
        }));
        let mut p = Player {
            stream: None,
            sink: None,
            state: Playback {
                volume: 0.,
                ..Default::default()
            },
            db,
            catalog,
            paused_since: None,
            prefs_dirty_at: None,
        };
        p.load(path.clone(), true, 0.).unwrap();
        thread::sleep(Duration::from_millis(150));
        p.tick();
        assert!(p.state.position > 0.);
        assert!(p.state.playing);
        for seconds in [3620., 12., 1800., 3840., 125.] {
            p.seek(seconds).unwrap();
            p.tick();
            assert!(
                (p.state.position - seconds).abs() < 0.2,
                "seek {} -> {}",
                seconds,
                p.state.position
            );
            assert_eq!(p.sink.as_ref().unwrap().len(), 1);
        }
        p.action(Action {
            kind: "pause".into(),
            path: None,
            value: None,
        })
        .unwrap();
        let paused = p.state.position;
        thread::sleep(Duration::from_millis(150));
        p.tick();
        assert!((p.state.position - paused).abs() < 0.05);
        assert!(!p.state.playing);
        p.action(Action {
            kind: "volume".into(),
            path: None,
            value: Some(0.23),
        })
        .unwrap();
        assert!((p.sink.as_ref().unwrap().volume() - 0.23).abs() < 0.001);
        p.release_audio_device();
        assert!(p.stream.is_none());
        p.flush_prefs_if_due(true);
        drop(p);
        let db = store::connect(&root).unwrap();
        let saved: PlaybackPrefs =
            serde_json::from_str(&store::setting(&db, "playback").unwrap()).unwrap();
        assert!((saved.volume - 0.23).abs() < 0.001);
        eprintln!("Real audio output: seek, pause, volume, idle release, prefs PASS");
    }
}
