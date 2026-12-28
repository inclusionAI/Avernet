import { config } from 'dotenv';
import { Agent } from '@mastra/core/agent';

config({ path: '../../.env.local' });
process.env.DEEPSEEK_API_KEY ??= process.env.OPENCLAW_OPENAI_API_KEY;
const agent = new Agent({ id: 'smoke', name: 'smoke', instructions: '请简短回答。', model: 'deepseek/deepseek-flash' });
const result = await agent.generate('只说：你好');
if (!result.text.trim()) throw new Error('模型未返回文本');
console.log('DeepSeek Mastra 调用成功');
