#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod audio;
mod library;
mod store;

use audio::{Action, Request, SharedPlayback};
use library::{Import, NotifyFn, SharedCatalog};
use serde::Serialize;
use std::{
    path::PathBuf,
    sync::{mpsc, Arc, Mutex},
    time::Duration,
};
use tauri::{Emitter, Manager, State};

struct AppState {
    root: PathBuf,
    catalog: SharedCatalog,
    playback: SharedPlayback,
    audio: mpsc::Sender<Request>,
    scanner: mpsc::Sender<Import>,
    mode: Mutex<(bool, bool)>,
}

#[derive(Serialize)]
struct Snapshot {
    catalog: Option<library::Catalog>,
    scanning: bool,
    playback: audio::Playback,
    folder: String,
    mini: bool,
    pinned: bool,
}

#[tauri::command]
fn snapshot(state: State<AppState>, revision: Option<u64>) -> Snapshot {
    let (mini, pinned) = *state.mode.lock().unwrap();
    let catalog = state.catalog.lock().unwrap();
    Snapshot {
        catalog: if revision == Some(catalog.revision) {
            None
        } else {
            Some(catalog.clone())
        },
        scanning: catalog.scanning,
        playback: state.playback.lock().unwrap().clone(),
        folder: state.root.join("file_mp3").display().to_string(),
        mini,
        pinned,
    }
}

async fn send_audio(tx: mpsc::Sender<Request>, action: Action) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let (reply, rx) = mpsc::channel();
        tx.send(Request { action, reply })
            .map_err(|_| "Bộ phát đã dừng".to_string())?;
        rx.recv().map_err(|_| "Bộ phát không phản hồi".to_string())?
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn control(state: State<'_, AppState>, action: Action) -> Result<(), String> {
    send_audio(state.audio.clone(), action).await
}

async fn import(tx: mpsc::Sender<Import>, paths: Vec<String>) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let (reply, rx) = mpsc::channel();
        tx.send(Import { paths, reply })
            .map_err(|_| "Bộ quét đã dừng".to_string())?;
        rx.recv().map_err(|_| "Bộ quét không phản hồi".to_string())?
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn add_paths(state: State<'_, AppState>, paths: Vec<String>) -> Result<Option<String>, String> {
    import(state.scanner.clone(), paths).await
}

#[tauri::command]
async fn refresh_library(state: State<'_, AppState>) -> Result<(), String> {
    import(state.scanner.clone(), Vec::new()).await.map(|_| ())
}

#[tauri::command]
async fn track_artwork(path: String) -> Option<String> {
    tauri::async_runtime::spawn_blocking(move || library::read_artwork(std::path::Path::new(&path)))
        .await
        .ok()
        .flatten()
}

#[tauri::command]
async fn choose_paths(folder: bool) -> Result<Vec<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dialog = rfd::FileDialog::new().set_title(if folder {
            "Chọn thư mục nhạc"
        } else {
            "Mở nhạc"
        });
        let paths = if folder {
            dialog.pick_folders()
        } else {
            dialog
                .add_filter(
                    "Audio",
                    &["mp3", "flac", "wav", "ogg", "m4a", "aac", "aiff", "aif", "mp4"],
                )
                .pick_files()
        };
        paths
            .unwrap_or_default()
            .into_iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect()
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
async fn open_youtube(app: tauri::AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    if let Some(w) = app.get_webview_window("youtube") {
        let _ = w.show();
        return w.set_focus().map_err(|e| e.to_string());
    }
    let _ = send_audio(
        state.audio.clone(),
        Action {
            kind: "pause".into(),
            path: None,
            value: None,
        },
    )
    .await;
    let url = tauri::Url::parse("https://www.youtube.com").map_err(|e| e.to_string())?;
    tauri::WebviewWindowBuilder::new(&app, "youtube", tauri::WebviewUrl::External(url))
        .title("YouTube")
        .inner_size(1100., 720.)
        .min_inner_size(480., 400.)
        .user_agent("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15")
        .build()
        .map_err(|e| e.to_string())?;
    Ok(())
}

#[tauri::command]
fn show_folder(state: State<AppState>) -> Result<(), String> {
    open::that(state.root.join("file_mp3")).map_err(|e| e.to_string())
}

#[tauri::command]
fn window_mode(
    window: tauri::WebviewWindow,
    state: State<AppState>,
    mini: bool,
    pinned: bool,
) -> Result<(), String> {
    use tauri::LogicalSize;
    window
        .set_min_size(Some(LogicalSize::new(
            if mini { 350. } else { 700. },
            if mini { 440. } else { 540. },
        )))
        .map_err(|e| e.to_string())?;
    window
        .set_size(LogicalSize::new(
            if mini { 370. } else { 860. },
            if mini { 440. } else { 600. },
        ))
        .map_err(|e| e.to_string())?;
    window.set_always_on_top(pinned).map_err(|e| e.to_string())?;
    *state.mode.lock().unwrap() = (mini, pinned);
    store::set(
        &store::connect(&state.root)?,
        "window",
        &serde_json::to_string(&(mini, pinned)).unwrap(),
    )
}

fn project_root() -> PathBuf {
    if let Some(root) = std::env::var_os("MOC_HOME") {
        return PathBuf::from(root);
    }
    let built = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .to_path_buf();
    if built.join("package.json").exists() {
        return built;
    }
    // Portable distribution: keep data and music beside the .app.
    if let Ok(exe) = std::env::current_exe() {
        for p in exe.ancestors() {
            if p.extension().is_some_and(|e| e == "app") {
                return p.parent().unwrap_or(p).to_path_buf();
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn media_keys(audio: mpsc::Sender<Request>, playback: SharedPlayback) {
    use souvlaki::{MediaControlEvent, MediaControls, MediaPlayback, PlatformConfig};
    let Ok(mut controls) = MediaControls::new(PlatformConfig {
        dbus_name: "local.moc.player",
        display_name: "mộc",
        hwnd: None,
    }) else {
        return;
    };
    let tx = audio.clone();
    let pb = playback.clone();
    let send = move |kind: &str| {
        let (reply, _rx) = mpsc::channel();
        let _ = tx.send(Request {
            action: Action {
                kind: kind.into(),
                path: None,
                value: None,
            },
            reply,
        });
    };
    if controls
        .attach(move |e| match e {
            MediaControlEvent::Play => {
                if !pb.lock().unwrap().playing {
                    send("toggle")
                }
            }
            MediaControlEvent::Pause | MediaControlEvent::Stop => send("pause"),
            MediaControlEvent::Toggle => send("toggle"),
            MediaControlEvent::Next => send("next"),
            MediaControlEvent::Previous => send("previous"),
            _ => {}
        })
        .is_err()
    {
        return;
    }
    std::thread::spawn(move || {
        let mut last = None;
        loop {
            let (path, playing, pos) = {
                let p = playback.lock().unwrap();
                (p.path.clone(), p.playing, p.position)
            };
            let st = (path.is_some(), playing);
            if last != Some(st) {
                let pb = if !st.0 {
                    MediaPlayback::Stopped
                } else if playing {
                    MediaPlayback::Playing {
                        progress: Some(souvlaki::MediaPosition(Duration::from_secs_f64(
                            pos.max(0.),
                        ))),
                    }
                } else {
                    MediaPlayback::Paused {
                        progress: Some(souvlaki::MediaPosition(Duration::from_secs_f64(
                            pos.max(0.),
                        ))),
                    }
                };
                let _ = controls.set_playback(pb);
                last = Some(st);
            }
            std::thread::sleep(Duration::from_millis(if playing { 500 } else { 1000 }));
        }
    });
}

fn discord_presence(playback: SharedPlayback, catalog: SharedCatalog) {
    use discord_rich_presence::{
        activity::{Activity, Assets, Timestamps},
        DiscordIpc, DiscordIpcClient,
    };
    std::thread::spawn(move || {
        let mut client: Option<DiscordIpcClient> = None;
        let mut last: Option<(Option<String>, bool)> = None;
        let mut backoff_secs: u64 = 5;
        loop {
            let (path, playing, pos) = {
                let p = playback.lock().unwrap();
                (p.path.clone(), p.playing, p.position)
            };
            let key = (path.clone(), playing);

            // When idle & disconnected, don't probe Discord IPC at all.
            if client.is_none() && !playing {
                std::thread::sleep(Duration::from_secs(5));
                continue;
            }
            if client.is_some() && last.as_ref() == Some(&key) {
                std::thread::sleep(Duration::from_secs(if playing { 3 } else { 5 }));
                continue;
            }
            if client.is_none() {
                let connected = DiscordIpcClient::new("1570279593871679508")
                    .ok()
                    .and_then(|mut c| c.connect().ok().map(|_| c));
                match connected {
                    Some(c) => {
                        client = Some(c);
                        backoff_secs = 5;
                    }
                    None => {
                        std::thread::sleep(Duration::from_secs(backoff_secs));
                        backoff_secs = (backoff_secs * 2).min(60);
                        continue;
                    }
                }
            }
            let c = client.as_mut().unwrap();
            let res = if let (Some(path), true) = (&path, playing) {
                let (title, artist) = catalog
                    .lock()
                    .unwrap()
                    .tracks
                    .iter()
                    .find(|t| &t.path == path)
                    .map(|t| (t.title.clone(), t.artist.clone()))
                    .unwrap_or_default();
                let start = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_secs() as i64)
                    .unwrap_or(0)
                    - pos as i64;
                let mut a = Activity::new()
                    .details(&title)
                    .timestamps(Timestamps::new().start(start))
                    .assets(Assets::new().large_text("mộc"));
                if !artist.is_empty() {
                    a = a.state(&artist);
                }
                c.set_activity(a)
            } else {
                c.clear_activity()
            };
            if res.is_err() {
                client = None;
                last = None;
                std::thread::sleep(Duration::from_secs(backoff_secs));
                backoff_secs = (backoff_secs * 2).min(60);
            } else {
                last = Some(key);
                std::thread::sleep(Duration::from_secs(3));
            }
        }
    });
}

fn quick_stop(audio: &mpsc::Sender<Request>) {
    let (reply, rx) = mpsc::channel();
    let _ = audio.send(Request {
        action: Action {
            kind: "stop".into(),
            path: None,
            value: None,
        },
        reply,
    });
    let _ = rx.recv_timeout(Duration::from_millis(250));
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let root = project_root();
            std::fs::create_dir_all(root.join("file_mp3"))?;
            let db = store::connect(&root).map_err(std::io::Error::other)?;
            let mode: (bool, bool) = store::setting(&db, "window")
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default();
            let emit_handle = app.handle().clone();
            let notify: NotifyFn = Arc::new(move || {
                let _ = emit_handle.emit("moc:changed", ());
            });
            let (catalog, scanner) = library::start(root.clone(), notify.clone());
            let (playback, audio) =
                audio::start(root.clone(), catalog.clone(), notify).map_err(std::io::Error::other)?;
            app.manage(AppState {
                root,
                catalog,
                playback,
                audio,
                scanner,
                mode: Mutex::new(mode),
            });
            if mode.0 || mode.1 {
                let state = app.state::<AppState>();
                window_mode(
                    app.get_webview_window("main").unwrap(),
                    state,
                    mode.0,
                    mode.1,
                )
                .map_err(std::io::Error::other)?;
            }
            media_keys(
                app.state::<AppState>().audio.clone(),
                app.state::<AppState>().playback.clone(),
            );
            discord_presence(
                app.state::<AppState>().playback.clone(),
                app.state::<AppState>().catalog.clone(),
            );
            let handle = app.handle().clone();
            app.get_webview_window("main")
                .unwrap()
                .on_window_event(move |event| {
                    if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                        let state = handle.state::<AppState>();
                        quick_stop(&state.audio);
                    }
                });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            snapshot,
            control,
            add_paths,
            refresh_library,
            track_artwork,
            choose_paths,
            show_folder,
            window_mode,
            open_youtube
        ])
        .build(tauri::generate_context!())
        .expect("Không khởi động được mộc")
        .run(|app, event| {
            if matches!(&event, tauri::RunEvent::ExitRequested { .. }) {
                let state = app.state::<AppState>();
                quick_stop(&state.audio);
            }
            #[cfg(target_os = "macos")]
            if let tauri::RunEvent::Opened { urls } = event {
                let paths: Vec<String> = urls
                    .into_iter()
                    .filter_map(|u| u.to_file_path().ok())
                    .map(|p| p.to_string_lossy().into_owned())
                    .collect();
                let state = app.state::<AppState>();
                let scanner = state.scanner.clone();
                let audio = state.audio.clone();
                let playback = state.playback.clone();
                tauri::async_runtime::spawn(async move {
                    match import(scanner, paths).await {
                        Ok(Some(path)) => {
                            let _ = send_audio(
                                audio,
                                Action {
                                    kind: "play".into(),
                                    path: Some(path),
                                    value: None,
                                },
                            )
                            .await;
                        }
                        Ok(None) => {
                            playback.lock().unwrap().error =
                                Some("Không tìm thấy file nhạc được hỗ trợ.".into())
                        }
                        Err(e) => playback.lock().unwrap().error = Some(e),
                    }
                });
            }
        });
}
