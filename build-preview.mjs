import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';

const read = path => readFile(new URL(path, import.meta.url), 'utf8');
const [html, styles, app] = await Promise.all([read('web/index.html'), read('web/styles.css'), read('web/app.mjs')]);
const script = 'data:text/javascript;base64,' + Buffer.from(app).toString('base64');
const policy = "default-src 'none'; script-src data:; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
const output = html.replace('<head>', `<head>\n  <meta http-equiv="Content-Security-Policy" content="${policy}">`)
  .replace('<link rel="stylesheet" href="styles.css">', () => `<style>\n${styles}\n</style>`)
  .replace('<script type="module" src="app.mjs"></script>', () => `<script type="module" src="${script}"></script>`);
const target = resolve(process.argv[2] || 'dist/index.html');
await mkdir(dirname(target), { recursive: true });
await writeFile(target, output, 'utf8');
console.log('已生成 ' + target);
