import { spawnSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { root } from './env.mjs';
mkdirSync(root+'/.local/test-fixtures',{recursive:true});
const result=spawnSync('ffmpeg',['-hide_banner','-loglevel','error','-f','lavfi','-i','aevalsrc=0.04*sin(2*PI*(220+80*sin(2*PI*t/23))*t):s=16000:d=3900','-c:a','libmp3lame','-q:a','5','-metadata','title=Kiểm tra VBR · 65 phút','-metadata','artist=mộc · kiểm thử',root+'/.local/test-fixtures/long-vbr.mp3','-y'],{stdio:'inherit'});
if(result.error)console.error('Cần ffmpeg trong PATH để tạo fixture:',result.error.message);
process.exit(result.status??1);
