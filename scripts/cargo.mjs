import { spawn } from 'node:child_process';
import { root, env } from './env.mjs';
const child=spawn('cargo',process.argv.slice(2),{cwd:root+'/src-tauri',env,stdio:'inherit'});
child.on('error',e=>{console.error(e.message);process.exit(1)});
child.on('exit',code=>process.exit(code??1));
