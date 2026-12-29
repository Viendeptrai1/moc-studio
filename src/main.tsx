import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { invoke, isTauri } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { getCurrentWebview } from '@tauri-apps/api/webview';
import {
  ArrowDownToLine,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Folder,
  FolderOpen,
  Leaf,
  ListMusic,
  Maximize2,
  Minimize2,
  Music2,
  Pause,
  Pin,
  Play,
  Plus,
  RefreshCw,
  Repeat,
  Repeat1,
  RotateCcw,
  RotateCw,
  Search,
  Shuffle,
  Volume1,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react';
import './style.css';

type Track = {
  path: string;
  title: string;
  artist: string;
  format: string;
  duration: number;
  missing: boolean;
  error: string | null;
};

type Playback = {
  path: string | null;
  playing: boolean;
  position: number;
  duration: number;
  volume: number;
  shuffle: boolean;
  repeat: string;
  error: string | null;
};

type Snapshot = {
  catalog: {
    revision: number;
    tracks: Track[];
    scanning: boolean;
    warning: string | null;
  };
  playback: Playback;
  folder: string;
  mini: boolean;
  pinned: boolean;
};

const initial: Snapshot = {
  catalog: { revision: 0, tracks: [], scanning: false, warning: null },
  playback: {
    path: null,
    playing: false,
    position: 0,
    duration: 0,
    volume: 0.7,
    shuffle: false,
    repeat: 'off',
    error: null,
  },
  folder: 'file_mp3',
  mini: false,
  pinned: false,
};

const time = (seconds: number) => {
  const n = Math.max(0, Math.floor(seconds));
  return n >= 3600
    ? `${Math.floor(n / 3600)}:${String(Math.floor(n / 60) % 60).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`
    : `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
};

type SongTableProps = {
  tracks: Track[];
  currentPath: string | null;
  playing: boolean;
  onPlay: (path: string) => void;
};

const SongTable = React.memo(function SongTable({
  tracks,
  currentPath,
  playing,
  onPlay,
}: SongTableProps) {
  return (
    <table className="song-table">
      <colgroup>
        <col className="col-index" />
        <col />
        <col className="col-time" />
        <col className="col-artist" />
        <col className="col-format" />
      </colgroup>
      <thead>
        <tr>
          <th aria-label="Trạng thái" />
          <th>Tên bài hát</th>
          <th>Thời gian</th>
          <th>Nghệ sĩ</th>
          <th>Loại</th>
        </tr>
      </thead>
      <tbody>
        {tracks.map((track, index) => {
          const isSelected = track.path === currentPath;
          return (
            <tr
              key={track.path}
              className={`${isSelected ? 'selected' : ''} ${track.missing ? 'missing' : ''}`}
            >
              <td className="track-index">
                {isSelected ? (
                  playing ? (
                    <span className="equalizer">
                      <i />
                      <i />
                      <i />
                    </span>
                  ) : (
                    <Pause size={11} />
                  )
                ) : (
                  index + 1
                )}
              </td>
              <td className="song-name">
                <button
                  title={
                    track.missing ? `Không tìm thấy file: ${track.path}` : track.title
                  }
                  onClick={() => onPlay(track.path)}
                >
                  {track.title}
                  {track.missing && (
                    <span className="missing-label"> · Không tìm thấy file</span>
                  )}
                </button>
              </td>
              <td className="track-time">{track.duration ? time(track.duration) : '—'}</td>
              <td title={track.artist}>{track.artist || '—'}</td>
              <td className="track-format">{track.format}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
});

function App() {
  const [data, setData] = useState(initial);
  const [artworkData, setArtworkData] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const [query, setQuery] = useState('');
  const [scrub, setScrub] = useState<number | null>(null);
  const native = isTauri();
  const mounted = useRef(true);
  const lastVolume = useRef(0.7);
  const revision = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    if (!native) return;
    try {
      const state = await invoke<
        Omit<Snapshot, 'catalog'> & {
          catalog: Snapshot['catalog'] | null;
          scanning: boolean;
        }
      >('snapshot', { revision: revision.current });
      if (mounted.current) {
        if (state.catalog) revision.current = state.catalog.revision;
        setData((prev) => ({
          ...state,
          catalog: {
            ...(state.catalog ?? prev.catalog),
            scanning: state.scanning,
          },
        }));
      }
    } catch (e) {
      if (mounted.current) setError(String(e));
    }
  }, [native]);

  const control = useCallback(
    async (kind: string, value?: number, path?: string) => {
      try {
        await invoke('control', { action: { kind, value, path } });
        await refresh();
      } catch (e) {
        setError(String(e));
      }
    },
    [refresh]
  );

  const playTrack = useCallback(
    (path: string) => {
      void control('play', undefined, path);
    },
    [control]
  );

  const refreshLibrary = useCallback(async () => {
    if (!native) return;
    setBusy(true);
    try {
      await invoke('refresh_library');
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      if (mounted.current) setBusy(false);
    }
  }, [native, refresh]);

  const add = useCallback(
    async (paths: string[]) => {
      if (!paths.length) return;
      setBusy(true);
      try {
        const first = await invoke<string | null>('add_paths', { paths });
        await refresh();
        if (first) await control('play', undefined, first);
        else setError('Không tìm thấy file nhạc được hỗ trợ trong lựa chọn này.');
      } catch (e) {
        setError(String(e));
      } finally {
        if (mounted.current) setBusy(false);
      }
    },
    [control, refresh]
  );

  const choose = useCallback(
    async (folder = false) => {
      if (!native) {
        setError('Mở app bằng npm run app để nghe nhạc từ bộ phát Rust.');
        return;
      }
      try {
        await add(await invoke<string[]>('choose_paths', { folder }));
      } catch (e) {
        setError(String(e));
      }
    },
    [add, native]
  );

  // Initial sync + reactive event subscription from Rust (media keys, scan done, track end)
  useEffect(() => {
    mounted.current = true;
    void refresh();
    if (!native) return () => { mounted.current = false; };
    let unlisten: (() => void) | undefined;
    let cancelled = false;
    void listen('moc:changed', () => {
      void refresh();
    }).then((fn) => {
      if (cancelled) fn();
      else unlisten = fn;
    });
    return () => {
      mounted.current = false;
      cancelled = true;
      unlisten?.();
    };
  }, [native, refresh]);

  // Poll position ONLY while playing or scanning; 0 intervals running when paused & idle.
  const shouldPoll = data.playback.playing || data.catalog.scanning;
  useEffect(() => {
    if (!native || !shouldPoll) return;
    let running = false;
    const id = setInterval(() => {
      if (!running) {
        running = true;
        void refresh().finally(() => {
          running = false;
        });
      }
    }, 400);
    return () => clearInterval(id);
  }, [native, shouldPoll, refresh]);

  // Lazy-load artwork ONLY for the currently active track.
  const activePath = data.playback.path;
  useEffect(() => {
    if (!native || !activePath) {
      setArtworkData(null);
      return;
    }
    let cancelled = false;
    void invoke<string | null>('track_artwork', { path: activePath })
      .then((art) => {
        if (!cancelled) setArtworkData(art);
      })
      .catch(() => {
        if (!cancelled) setArtworkData(null);
      });
    return () => {
      cancelled = true;
    };
  }, [native, activePath]);

  useEffect(() => {
    if (!native) return;
    let dispose: (() => void) | undefined;
    let cancelled = false;
    void getCurrentWebview()
      .onDragDropEvent((e) => {
        if (e.payload.type === 'enter' || e.payload.type === 'over') setDrag(true);
        else {
          setDrag(false);
          if (e.payload.type === 'drop') void add(e.payload.paths);
        }
      })
      .then((fn) => {
        if (cancelled) fn();
        else dispose = fn;
      });
    return () => {
      cancelled = true;
      dispose?.();
    };
  }, [native, add]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.metaKey && e.key.toLowerCase() === 'o') {
        e.preventDefault();
        void choose(e.shiftKey);
        return;
      }
      if (e.metaKey && e.key.toLowerCase() === 'r') {
        e.preventDefault();
        void refreshLibrary();
        return;
      }
      if (
        e.target instanceof HTMLElement &&
        (e.target.matches('input,textarea,select') || e.target.isContentEditable)
      ) {
        return;
      }
      if (e.code === 'Space') {
        e.preventDefault();
        void control('toggle');
      }
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        void control('skip', e.key === 'ArrowLeft' ? -15 : 15);
      }
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [control, choose, refreshLibrary]);

  const p = data.playback;
  const allTracks = data.catalog.tracks;

  const t = useMemo(
    () => allTracks.find((track) => track.path === p.path),
    [allTracks, p.path]
  );

  const tracks = useMemo(() => {
    const q = query.trim().toLocaleLowerCase('vi');
    if (!q) return allTracks;
    return allTracks.filter((track) =>
      (track.title + ' ' + track.artist).toLocaleLowerCase('vi').includes(q)
    );
  }, [allTracks, query]);

  const totalDuration = useMemo(
    () => allTracks.reduce((sum, track) => sum + track.duration, 0),
    [allTracks]
  );

  const duration = p.duration || t?.duration || 0;
  const position = scrub ?? p.position;
  const isScanning = busy || data.catalog.scanning;

  const changeMode = async (mini: boolean, pinned = data.pinned) => {
    try {
      await invoke('window_mode', { mini, pinned });
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const visibleError = error || p.error || data.catalog.warning;

  const artwork = (
    <div
      className={`artwork ${artworkData ? 'has-art' : ''}`}
      style={
        {
          '--cover-hue': `${[...(t?.title || 'mộc')].reduce((a, c) => a + c.charCodeAt(0), 0) % 45 + 65}deg`,
        } as React.CSSProperties
      }
    >
      {artworkData ? (
        <img src={artworkData} alt={`Bìa ${t?.title || ''}`} />
      ) : (
        <>
          <span className="cover-caption">mộc / local sessions</span>
          <div className="cover-orbit" />
          <span className="cover-title">{t?.title || 'Một chút\nnhạc thôi.'}</span>
          <span className="cover-footer">
            {t ? t.format + ' · OFFLINE' : 'CHẬM LẠI & LẮNG NGHE'}
            <Leaf size={16} />
          </span>
        </>
      )}
    </div>
  );

  const transport = (
    <div className="transport">
      <button
        className="icon-button"
        title="Bài trước"
        onClick={() => void control('previous')}
      >
        <ChevronLeft size={19} />
      </button>
      <button
        className="skip-button"
        title="Lùi 15 giây"
        onClick={() => void control('skip', -15)}
      >
        <RotateCcw size={19} />
        <span>15</span>
      </button>
      <button
        className="play-button"
        title={p.playing ? 'Tạm dừng · Space' : 'Phát · Space'}
        onClick={() => void control('toggle')}
      >
        {p.playing ? (
          <Pause size={21} fill="currentColor" />
        ) : (
          <Play size={21} fill="currentColor" />
        )}
      </button>
      <button
        className="skip-button"
        title="Tiến 15 giây"
        onClick={() => void control('skip', 15)}
      >
        <RotateCw size={19} />
        <span>15</span>
      </button>
      <button
        className="icon-button"
        title="Bài sau"
        onClick={() => void control('next')}
      >
        <ChevronRight size={19} />
      </button>
    </div>
  );

  const timeline = (
    <div className="timeline">
      <input
        aria-label="Vị trí nghe"
        type="range"
        min={0}
        max={duration || 1}
        step="0.1"
        value={Math.min(position, duration || 1)}
        disabled={!t || !duration}
        onChange={(e) => setScrub(Number(e.target.value))}
        onPointerUp={(e) => {
          void control('seek', Number(e.currentTarget.value));
          setScrub(null);
        }}
        onPointerCancel={() => setScrub(null)}
        onKeyUp={(e) => {
          void control('seek', Number(e.currentTarget.value));
          setScrub(null);
        }}
        style={
          {
            '--progress': `${duration ? (position / duration) * 100 : 0}%`,
          } as React.CSSProperties
        }
      />
      <div className="time-labels">
        <span>{time(position)}</span>
        <span>{duration ? `−${time(Math.max(0, duration - position))}` : '0:00'}</span>
      </div>
    </div>
  );

  const volume = (
    <div className="volume">
      <button
        className="icon-button"
        title={p.volume ? 'Tắt tiếng' : 'Bật tiếng'}
        onClick={() => {
          if (p.volume) {
            lastVolume.current = p.volume;
            void control('volume', 0);
          } else {
            void control('volume', lastVolume.current);
          }
        }}
      >
        {p.volume === 0 ? <VolumeX size={15} /> : <Volume1 size={15} />}
      </button>
      <input
        aria-label="Âm lượng"
        type="range"
        min="0"
        max="1"
        step="0.01"
        value={p.volume}
        onChange={(e) => void control('volume', Number(e.target.value))}
        style={{ '--progress': `${p.volume * 100}%` } as React.CSSProperties}
      />
      <Volume2 size={15} />
    </div>
  );

  const modes = (
    <div className="playback-modes">
      <button
        className={`icon-button ${p.shuffle ? 'active' : ''}`}
        aria-pressed={p.shuffle}
        title="Phát ngẫu nhiên"
        onClick={() => void control('shuffle')}
      >
        <Shuffle size={15} />
      </button>
      <button
        className={`icon-button ${p.repeat !== 'off' ? 'active' : ''}`}
        aria-pressed={p.repeat !== 'off'}
        title={`Lặp: ${p.repeat === 'off' ? 'tắt' : p.repeat === 'one' ? 'một bài' : 'tất cả'}`}
        onClick={() => void control('repeat')}
      >
        {p.repeat === 'one' ? <Repeat1 size={16} /> : <Repeat size={16} />}
      </button>
    </div>
  );

  return (
    <main className={`silver ${data.mini ? 'mini' : 'full'} ${drag ? 'dragging' : ''}`}>
      <header className="chrome-header">
        <span className="app-name">
          mộc <span>— {data.mini ? 'Mini Player' : 'Nghe tiếp thôi.'}</span>
        </span>
        <div className="window-tools">
          {data.mini && (
            <button
              className={`icon-button ${data.pinned ? 'active' : ''}`}
              title="Luôn nổi trên cùng"
              aria-pressed={data.pinned}
              onClick={() => void changeMode(true, !data.pinned)}
            >
              <Pin size={13} />
            </button>
          )}
          <button
            className="icon-button"
            title={data.mini ? 'Mở playlist' : 'Chế độ mini'}
            onClick={() => void changeMode(!data.mini)}
          >
            {data.mini ? <Maximize2 size={13} /> : <Minimize2 size={13} />}
          </button>
        </div>
      </header>

      {!data.mini ? (
        <>
          <div className="toolbar">
            {transport}
            <div className="lcd">
              <div className="lcd-song" title={t?.title}>
                {t?.title || 'Chọn một bản nhạc'}
              </div>
              <div className="lcd-artist">
                {t
                  ? t.artist || `${t.format} · Nhạc trên máy`
                  : 'Nhạc của bạn. Khoảng riêng của bạn.'}
              </div>
              {timeline}
            </div>
            {volume}
          </div>

          <div className="workspace">
            <aside className="sidebar">
              <div className="sidebar-heading">THƯ VIỆN</div>
              <button className="source selected" onClick={() => setQuery('')}>
                <Music2 size={17} />
                <span>Âm nhạc</span>
                <small>{allTracks.length}</small>
              </button>
              <button
                className="source"
                title="Mở YouTube"
                onClick={() => void invoke('open_youtube').catch((e) => setError(String(e)))}
              >
                <Play size={16} />
                <span>YouTube</span>
                <ArrowUpRight size={12} />
              </button>
              <button
                className="source"
                title={data.folder}
                onClick={() => void invoke('show_folder').catch((e) => setError(String(e)))}
              >
                <Folder size={16} />
                <span>file_mp3</span>
                <ArrowUpRight size={12} />
              </button>
              <div className="sidebar-heading playlist-heading">PLAYLIST</div>
              <div className="playlist-name">
                <ListMusic size={15} />
                <span>Nghe tiếp thôi.</span>
              </div>
              <div className="sidebar-bottom">
                <div className="sidebar-art">{artwork}</div>
                <div className="cover-info">
                  <strong title={t?.title}>{t?.title || 'mộc · Local Sessions'}</strong>
                  <span>{t?.artist || 'Chỉ bạn và âm nhạc.'}</span>
                </div>
                <button
                  className="folder-status"
                  title="Quét lại thư mục file_mp3 · ⌘R"
                  disabled={isScanning}
                  onClick={() => void refreshLibrary()}
                >
                  <span className={`status-dot ${isScanning ? 'scanning' : ''}`} />
                  {isScanning ? 'Đang quét nhạc…' : 'Làm mới thư viện'}
                </button>
              </div>
            </aside>

            <section className="library" aria-label="Thư viện nhạc">
              <div className="library-toolbar">
                <span className="library-title">
                  <Music2 size={16} /> Âm nhạc
                </span>
                <div className="library-controls">
                  <button
                    className="icon-button"
                    title="Làm mới thư viện · ⌘R"
                    disabled={isScanning}
                    onClick={() => void refreshLibrary()}
                  >
                    <RefreshCw size={13} className={isScanning ? 'spin' : ''} />
                  </button>
                  <label className="search">
                    <Search size={13} />
                    <input
                      aria-label="Tìm trong thư viện"
                      placeholder="Tìm kiếm"
                      value={query}
                      onChange={(e) => setQuery(e.target.value)}
                    />
                    {query && (
                      <button
                        className="clear-search"
                        title="Xóa tìm kiếm"
                        onClick={() => setQuery('')}
                      >
                        <X size={11} />
                      </button>
                    )}
                  </label>
                </div>
              </div>

              <div className="table-scroll">
                <SongTable
                  tracks={tracks}
                  currentPath={p.path}
                  playing={p.playing}
                  onPlay={playTrack}
                />
                {!allTracks.length && (
                  <div className="empty-library">
                    <Music2 size={42} strokeWidth={1} />
                    <h1>Nhạc của bạn, ở đây.</h1>
                    <p>
                      Chép nhạc vào folder <b>file_mp3</b> rồi bấm Làm mới, hoặc kéo file vào
                      cửa sổ.
                    </p>
                    <button className="silver-button" onClick={() => void choose()}>
                      Mở file nhạc…
                    </button>
                  </div>
                )}
                {!!query && !tracks.length && (
                  <p className="no-results">Không tìm thấy bài hát phù hợp.</p>
                )}
              </div>

              <div className="drop-zone">
                <ArrowDownToLine size={15} />
                <span>Kéo file hoặc folder vào đây</span>
                <button className="silver-button" onClick={() => void choose()}>
                  Mở file… <kbd>⌘O</kbd>
                </button>
                <button
                  className="silver-button"
                  title="Chọn folder · ⇧⌘O"
                  onClick={() => void choose(true)}
                >
                  <FolderOpen size={14} />
                </button>
              </div>
            </section>
          </div>

          <footer className="statusbar">
            <div className="status-actions">
              <button
                className="icon-button"
                title="Thêm file"
                onClick={() => void choose()}
              >
                <Plus size={16} />
              </button>
              {modes}
            </div>
            <span className="library-summary">
              {allTracks.length} bài hát · {time(totalDuration)}
              {query ? ` · ${tracks.length} kết quả` : ''}
            </span>
            <span className="statusbar-spacer" />
          </footer>
        </>
      ) : (
        <section className="mini-body">
          {artwork}
          <div className="song-info">
            <h1 title={t?.title}>{t?.title || 'Chọn một bản nhạc'}</h1>
            <p>{t ? t.artist || `${t.format} · Nhạc trên máy` : 'Nghe tiếp thôi.'}</p>
          </div>
          <div className="mini-lcd">{timeline}</div>
          {transport}
          <div className="mini-bottom">
            {modes}
            {volume}
          </div>
        </section>
      )}

      {visibleError && (
        <div className="toast" role="alert">
          <span>{visibleError}</span>
          <button
            className="icon-button"
            title="Đóng thông báo"
            onClick={() => {
              setError('');
              void control('dismiss');
            }}
          >
            <X size={15} />
          </button>
        </div>
      )}

      {!native && (
        <div className="preview-banner">
          Giao diện xem trước · Chạy <code>npm run app</code> để nghe nhạc từ Rust.
        </div>
      )}

      {drag && (
        <div className="drag-overlay">
          <FolderOpen size={38} />
          <strong>Thả xuống, nghe ngay.</strong>
          <span>Nhạc vẫn nằm nguyên trong folder của bạn.</span>
        </div>
      )}
    </main>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
