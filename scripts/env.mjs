import { fileURLToPath } from 'node:url';
import path from 'node:path';
export const root = fileURLToPath(new URL('../', import.meta.url));
export const env = { ...process.env, RUSTUP_HOME: path.join(root,'.tools/rustup'), CARGO_HOME: path.join(root,'.tools/cargo'), PATH: path.join(root,'.tools/cargo/bin') + path.delimiter + process.env.PATH };
