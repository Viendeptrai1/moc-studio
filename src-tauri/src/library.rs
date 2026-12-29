use crate::store;
use base64::{engine::general_purpose::STANDARD, Engine};
use lofty::{
    file::{AudioFile, TaggedFileExt},
    tag::Accessor,
};
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::{mpsc, Arc, Mutex},
    thread,
    time::UNIX_EPOCH,
};
use walkdir::WalkDir;

#[derive(Clone, PartialEq, Serialize, Deserialize)]
pub struct Track {
    pub path: String,
    pub title: String,
    pub artist: String,
    pub format: String,
    pub duration: f64,
    pub missing: bool,
    pub error: Option<String>,
}

#[derive(Clone, Default, Serialize)]
pub struct Catalog {
    pub revision: u64,
    pub tracks: Vec<Track>,
    pub scanning: bool,
    pub warning: Option<String>,
}

pub struct Import {
    pub paths: Vec<String>,
    pub reply: mpsc::Sender<Result<Option<String>, String>>,
}

pub type SharedCatalog = Arc<Mutex<Catalog>>;
pub type NotifyFn = Arc<dyn Fn() + Send + Sync>;

pub fn supported(p: &Path) -> bool {
    matches!(
        p.extension()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_lowercase()
            .as_str(),
        "mp3" | "flac" | "wav" | "ogg" | "m4a" | "aac" | "aiff" | "aif" | "mp4"
    )
}

pub fn read_artwork(path: &Path) -> Option<String> {
    let file = lofty::read_from_path(path).ok()?;
    let tag = file.primary_tag().or_else(|| file.first_tag())?;
    let pic = tag
        .pictures()
        .iter()
        .find(|p| p.data().len() < 8 * 1024 * 1024)?;
    let mime = pic
        .mime_type()
        .map(|m| m.to_string())
        .unwrap_or_else(|| "image/jpeg".into());
    if matches!(mime.as_str(), "image/jpeg" | "image/png" | "image/webp") {
        Some(format!("data:{mime};base64,{}", STANDARD.encode(pic.data())))
    } else {
        None
    }
}

fn metadata(path: &Path) -> Track {
    let mut track = Track {
        path: path.to_string_lossy().into_owned(),
        title: path
            .file_stem()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned(),
        artist: String::new(),
        format: path
            .extension()
            .unwrap_or_default()
            .to_string_lossy()
            .to_uppercase(),
        duration: 0.,
        missing: false,
        error: None,
    };
    match lofty::read_from_path(path) {
        Ok(file) => {
            track.duration = file.properties().duration().as_secs_f64();
            if let Some(tag) = file.primary_tag().or_else(|| file.first_tag()) {
                if let Some(title) = tag.title().filter(|s| !s.trim().is_empty()) {
                    track.title = title.into_owned();
                }
                if let Some(artist) = tag.artist() {
                    track.artist = artist.into_owned();
                }
            }
        }
        Err(e) => track.error = Some(format!("Không đọc được thông tin file: {e}")),
    }
    track
}

fn fingerprint(path: &Path) -> Option<String> {
    let m = path.metadata().ok()?;
    Some(format!(
        "{}:{}",
        m.len(),
        m.modified().ok()?.duration_since(UNIX_EPOCH).ok()?.as_nanos()
    ))
}

fn scan(
    db: &Connection,
    fixed: &Path,
    extra: &[String],
    shared: &SharedCatalog,
) -> Result<Option<String>, String> {
    shared.lock().unwrap().scanning = true;
    let mut cached: HashMap<String, (Track, String)> = HashMap::new();
    let mut stmt = db
        .prepare("SELECT path,metadata,fingerprint FROM tracks ORDER BY rowid")
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ))
        })
        .map_err(|e| e.to_string())?;
    let mut order = Vec::new();
    for row in rows {
        let (path, json, stamp) = row.map_err(|e| e.to_string())?;
        if let Ok(t) = serde_json::from_str::<Track>(&json) {
            order.push(path.clone());
            cached.insert(path, (t, stamp));
        }
    }
    let mut roots = vec![fixed.to_path_buf()];
    let mut stmt = db
        .prepare("SELECT path FROM roots")
        .map_err(|e| e.to_string())?;
    for row in stmt
        .query_map([], |r| r.get::<_, String>(0))
        .map_err(|e| e.to_string())?
    {
        roots.push(PathBuf::from(row.map_err(|e| e.to_string())?));
    }
    for p in extra {
        let p = PathBuf::from(p);
        if !p.exists() {
            return Err(format!("Không tìm thấy: {}", p.display()));
        }
        if p.is_dir() {
            db.execute(
                "INSERT OR IGNORE INTO roots VALUES(?1)",
                [p.to_string_lossy().as_ref()],
            )
            .map_err(|e| e.to_string())?;
        }
        roots.push(p);
    }
    // Retain individual files and missing playlist entries, even outside watched roots.
    roots.extend(order.iter().map(PathBuf::from));
    let mut files = Vec::new();
    let mut seen = HashSet::new();
    let mut warning = None;
    for root in roots {
        if root.is_dir() {
            for entry in WalkDir::new(root).follow_links(false).sort_by_file_name() {
                match entry {
                    Ok(e) if e.file_type().is_file() && supported(e.path()) => {
                        files.push(e.path().to_path_buf())
                    }
                    Err(e) => warning = Some(format!("Có folder không đọc được: {e}")),
                    _ => {}
                }
            }
        } else if supported(&root) {
            files.push(root);
        }
    }
    let mut first = None;
    for path in files {
        let path = path.canonicalize().unwrap_or(path);
        let key = path.to_string_lossy().into_owned();
        if !seen.insert(key.clone()) {
            continue;
        }
        if first.is_none()
            && extra
                .iter()
                .any(|e| path == PathBuf::from(e) || path.starts_with(e))
            && path.exists()
        {
            first = Some(key.clone());
        }
        let stamp = fingerprint(&path);
        if let Some((t, old)) = cached.get_mut(&key) {
            t.missing = stamp.is_none();
            if stamp.as_ref() == Some(old) || stamp.is_none() {
                continue;
            }
        }
        if let Some(stamp) = stamp {
            let t = metadata(&path);
            db.execute(
                "INSERT INTO tracks(path,metadata,fingerprint) VALUES(?1,?2,?3) ON CONFLICT(path) DO UPDATE SET metadata=excluded.metadata,fingerprint=excluded.fingerprint",
                params![key, serde_json::to_string(&t).map_err(|e| e.to_string())?, stamp],
            )
            .map_err(|e| e.to_string())?;
            if !cached.contains_key(&key) {
                order.push(key.clone());
            }
            cached.insert(key, (t, stamp));
        }
    }
    let tracks: Vec<Track> = order
        .into_iter()
        .filter_map(|k| {
            cached.remove(&k).map(|(mut t, _)| {
                t.missing = !Path::new(&t.path).is_file();
                t
            })
        })
        .collect();
    let mut catalog = shared.lock().unwrap();
    let changed = catalog.revision == 0 || catalog.tracks != tracks || catalog.warning != warning;
    let revision = if changed {
        catalog.revision + 1
    } else {
        catalog.revision
    };
    *catalog = Catalog {
        revision,
        tracks,
        scanning: false,
        warning,
    };
    Ok(first)
}

pub fn start(root: PathBuf, notify: NotifyFn) -> (SharedCatalog, mpsc::Sender<Import>) {
    let shared = Arc::new(Mutex::new(Catalog::default()));
    let out = shared.clone();
    let (tx, rx) = mpsc::channel::<Import>();
    thread::spawn(move || {
        let db = match store::connect(&root) {
            Ok(db) => db,
            Err(e) => {
                out.lock().unwrap().warning = Some(e);
                notify();
                return;
            }
        };
        // Initial scan once on startup; afterwards only scan on explicit refresh or file drop/add.
        if let Err(e) = scan(&db, &root.join("file_mp3"), &[], &out) {
            let mut c = out.lock().unwrap();
            c.scanning = false;
            c.warning = Some(e);
        }
        notify();
        while let Ok(import) = rx.recv() {
            let result = scan(&db, &root.join("file_mp3"), &import.paths, &out);
            if result.is_err() {
                out.lock().unwrap().scanning = false;
            }
            notify();
            let _ = import.reply.send(result);
        }
    });
    (shared, tx)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folder_sync_unicode_dedup_missing_and_revision_stability() {
        let root = std::env::temp_dir().join(format!("moc-library-test-{}", std::process::id()));
        let folder = root.join("file_mp3/một folder con");
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join("Nhạc tiếng Việt.mp3");
        let fixture =
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../.local/test-fixtures/long-vbr.mp3");
        std::fs::copy(&fixture, &path).unwrap();
        let db = store::connect(&root).unwrap();
        let shared = Arc::new(Mutex::new(Catalog::default()));

        scan(&db, &root.join("file_mp3"), &[], &shared).unwrap();
        let key = path.canonicalize().unwrap().to_string_lossy().into_owned();
        assert_eq!(shared.lock().unwrap().tracks.len(), 1);
        assert!(shared.lock().unwrap().tracks[0].title.contains("65 phút"));
        let rev1 = shared.lock().unwrap().revision;
        assert_eq!(rev1, 1);

        // Re-scanning unchanged directory must NOT bump revision
        scan(&db, &root.join("file_mp3"), &[key.clone()], &shared).unwrap();
        assert_eq!(shared.lock().unwrap().tracks.len(), 1);
        assert_eq!(shared.lock().unwrap().revision, rev1);

        // Removing file marks missing and bumps revision
        std::fs::remove_file(&path).unwrap();
        scan(&db, &root.join("file_mp3"), &[], &shared).unwrap();
        assert!(shared.lock().unwrap().tracks[0].missing);
        assert!(shared.lock().unwrap().revision > rev1);

        // Restoring file clears missing
        std::fs::copy(&fixture, &path).unwrap();
        scan(&db, &root.join("file_mp3"), &[], &shared).unwrap();
        assert!(!shared.lock().unwrap().tracks[0].missing);

        // Corrupted file reports error
        let bad = folder.join("file lỗi.wav");
        std::fs::write(bad, b"invalid audio").unwrap();
        scan(&db, &root.join("file_mp3"), &[], &shared).unwrap();
        assert!(shared.lock().unwrap().tracks.iter().any(|t| t.error.is_some()));

        std::fs::remove_dir_all(root).unwrap();
    }
}
