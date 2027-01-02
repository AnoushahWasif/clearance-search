// Stands in for Ollama: answers with the first sentence of the first passage it is given. The real model is asked in
// its own workflow.
import { createServer } from 'node:http';

createServer((request, response) => {
  let body = '';
  request.on('data', (part: Buffer) => (body += part.toString()));
  request.on('end', () => {
    response.setHeader('content-type', 'application/json');
    if (!body) {
      response.end('{}');
      return;
    }
    const sent = JSON.parse(body) as { messages: { content: string }[] };
    const { passages } = JSON.parse(sent.messages[1]?.content ?? '{}') as { passages: { text: string }[] };
    const text = `${passages[0]?.text.split('. ')[0]?.replace(/\.$/, '')}.`;
    const content = JSON.stringify({ found: true, claims: [{ text, sources: [1] }] });
    setTimeout(() => response.end(JSON.stringify({ message: { role: 'assistant', content } })), 1500);
  });
}).listen(11500, '127.0.0.1');
