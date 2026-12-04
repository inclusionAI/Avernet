// Wiring fixture only. No LLM: respond according to the SOUL marker that OpenClaw
// actually put in the system prompt. Never use this service as a quality judge.
const http = require('node:http');
http.createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk;
  const body = JSON.parse(raw);
  const messages = body.messages || [];
  const system = JSON.stringify(messages.filter(m => ['system','developer'].includes(m.role)));
  const plus = system.includes('IFEVAL_CANDIDATE_PROBE');
  const minus = system.includes('IFEVAL_PARENT_PROBE');
  if (plus === minus) { res.writeHead(422); return res.end(); }
  const answer = plus ? '"probe succeeded"' : 'probe, baseline';
  const common = {id:'chatcmpl-probe',model:'probe-model',created:1};
  const usage = {prompt_tokens:100,completion_tokens:4,total_tokens:104};
  if (!body.stream) return res.end(JSON.stringify({...common,object:'chat.completion',usage,
    choices:[{index:0,message:{role:'assistant',content:answer},finish_reason:'stop'}]}));
  res.writeHead(200, {'content-type':'text/event-stream'});
  for (const [delta, finish] of [[{role:'assistant',content:answer},null],[{},'stop']]) {
    res.write('data: '+JSON.stringify({...common,object:'chat.completion.chunk',usage,
      choices:[{index:0,delta,finish_reason:finish}]})+'\n\n');
  }
  res.end('data: [DONE]\n\n');
}).listen(8080,'0.0.0.0');
