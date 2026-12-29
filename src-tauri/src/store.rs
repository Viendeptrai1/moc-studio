use rusqlite::{params, Connection};
use std::{path::Path, time::Duration};

pub fn connect(root: &Path) -> Result<Connection, String> {
    std::fs::create_dir_all(root.join(".local")).map_err(|e| e.to_string())?;
    let db = Connection::open(root.join(".local/moc.sqlite3")).map_err(|e| e.to_string())?;
    db.busy_timeout(Duration::from_secs(5)).map_err(|e| e.to_string())?;
    db.execute_batch("PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS tracks(path TEXT PRIMARY KEY, metadata TEXT NOT NULL, fingerprint TEXT NOT NULL, position REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS roots(path TEXT PRIMARY KEY);") .map_err(|e| e.to_string())?;
    Ok(db)
}
pub fn setting(db: &Connection, key: &str) -> Option<String> {
    db.query_row("SELECT value FROM settings WHERE key=?1", [key], |r| r.get(0)).ok()
}
pub fn set(db: &Connection, key: &str, value: &str) -> Result<(), String> {
    db.execute("INSERT INTO settings VALUES(?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value", params![key,value]).map_err(|e|e.to_string())?;
    Ok(())
}
#[allow(dead_code)]
pub fn position(db: &Connection, path: &str) -> f64 {
    db.query_row("SELECT position FROM tracks WHERE path=?1", [path], |r| r.get(0)).unwrap_or(0.0)
}
#[allow(dead_code)]
pub fn save_position(db: &Connection, path: &str, seconds: f64) -> Result<(), String> {
    db.execute("UPDATE tracks SET position=?2 WHERE path=?1", params![path,seconds]).map_err(|e|e.to_string())?;
    Ok(())
}
