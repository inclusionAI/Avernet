// One-shot sandbox rendezvous. No upstream URL, credentials, tools or outbound
// connection. Only the controller may connect to :8080 (deployment policy).
const http = require('node:http');
const {spawn} = require('node:child_process');
const engine = process.argv[1];
let phase = 'ready', first, provider, streaming, model, last;
async function read(req) {
  const chunks = []; let size = 0;
  for await (const chunk of req) {
    if ((size += chunk.length) > 300000) throw Error();
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks));
}
function json(res, code, value) {
  if (!res || res.writableEnded) return;
  res.writeHead(code, {'content-type':'application/json'}); res.end(JSON.stringify(value));
}
function fail() {
  phase = 'failed'; json(first, 502, {}); json(last, 502, {}); json(provider, 502, {});
}
http.createServer(async (req, res) => {
  try {
    if (phase !== 'started' || req.method !== 'POST' || req.url !== '/v1/chat/completions') return json(res, 409, {});
    phase = 'reading'; const body = await read(req);
    if (body.model !== model || body.tools?.length || !Array.isArray(body.messages)) throw Error();
    const messages = body.messages.map(({role,content}) => {
      if (Array.isArray(content)) content = content.map(p => {
        if (p.type !== 'text' || typeof p.text !== 'string') throw Error(); return p.text;
      }).join('\n');
      if (!['user','system','developer','assistant'].includes(role) || typeof content !== 'string') throw Error();
      return {role:role === 'developer' ? 'system' : role, content};
    });
    streaming = body.stream; provider = res; phase = 'model'; json(first, 200, {messages});
  } catch { json(res, 400, {}); fail(); }
}).listen(8081, '127.0.0.1');
http.createServer(async (req, res) => {
  try {
    if (req.method === 'GET' && req.url === '/ready') return json(res, 200, {});
    if (req.method !== 'POST') return json(res, 404, {});
    if (phase === 'ready' && req.url === '/turn') {
      first = res; phase = 'started'; const input = await read(req); model = input.model;
      const proc = spawn(process.execPath, ['-e',engine], {env:{...process.env, IFEVAL_LOOPBACK:'1'}, stdio:['pipe','pipe','ignore']});
      let out = ''; proc.stdout.on('data', b => {out += b; if (out.length > 200000) proc.kill();});
      proc.on('error', fail); proc.stdin.on('error', fail);
      proc.on('close', code => {
        try {
          if (code !== 0 || phase !== 'finishing') throw Error();
          json(last, 200, JSON.parse(out)); phase = 'done';
        } catch { fail(); }
      });
      proc.stdin.end(JSON.stringify(input)); return;
    }
    if (phase === 'model' && req.url === '/finish') {
      last = res; phase = 'finishing'; const {text,tokens} = await read(req);
      const common = {id:'chatcmpl-ifeval', model, created:Math.floor(Date.now()/1000)};
      // Only total usage is supplied by the platform. Don't invent a token split.
      const usage = {total_tokens:tokens};
      if (!streaming) json(provider, 200, {...common,object:'chat.completion',usage,choices:[{index:0,message:{role:'assistant',content:text},finish_reason:'stop'}]});
      else {
        provider.writeHead(200, {'content-type':'text/event-stream'});
        for (const [delta, finish] of [[{role:'assistant',content:text},null],[{},'stop']])
          provider.write('data: '+JSON.stringify({...common,object:'chat.completion.chunk',usage,choices:[{index:0,delta,finish_reason:finish}]})+'\n\n');
        provider.end('data: [DONE]\n\n');
      }
      return;
    }
    json(res, 409, {});
  } catch { json(res, 400, {}); fail(); }
}).listen(8080, '0.0.0.0');
