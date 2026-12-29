import { spawn } from 'node:child_process';
import path from 'node:path';
import { root, env } from './env.mjs';
const child = spawn(path.join(root,'node_modules/.bin/tauri'), process.argv.slice(2), { cwd:root, env, stdio:'inherit' });
child.on('error', e=>{console.error(e.message);process.exit(1)});
child.on('exit', code=>process.exit(code ?? 1));
