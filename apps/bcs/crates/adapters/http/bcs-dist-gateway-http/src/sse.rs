//! Server-Sent Events read back from a forwarded stream.
//!
//! Lines end in LF, CRLF or CR. A blank line dispatches the event if it has
//! data; comment lines and unknown fields are ignored, and an incomplete event
//! at the end of the stream is dropped, as the SSE standard requires.

use anyhow::Result;
use axum::body::Bytes;
use futures::{Stream, StreamExt, stream::BoxStream};
use std::collections::VecDeque;

/// One event of a forwarded A2A stream. `data` holds one JSON-RPC response.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SseEvent {
    /// The event's own `id:` field, if it had one: the cursor a client sends
    /// back as `Last-Event-ID` to resume.
    pub id: Option<String>,
    /// The `event:` field, if any.
    pub event: Option<String>,
    /// The `data:` lines, joined with line feeds.
    pub data: String,
}

#[derive(Default)]
struct Parser {
    line: Vec<u8>,
    after_cr: bool,
    id: Option<String>,
    event: Option<String>,
    data: Option<String>,
    ready: VecDeque<SseEvent>,
}

impl Parser {
    fn feed(&mut self, chunk: &[u8]) {
        for &byte in chunk {
            if self.after_cr {
                self.after_cr = false;
                if byte == b'\n' {
                    continue;
                }
            }
            match byte {
                b'\n' => self.end_line(),
                b'\r' => {
                    self.after_cr = true;
                    self.end_line();
                }
                other => self.line.push(other),
            }
        }
    }

    fn end_line(&mut self) {
        let line = std::mem::take(&mut self.line);
        let line = String::from_utf8_lossy(&line);
        if line.is_empty() {
            let id = self.id.take();
            let event = self.event.take();
            if let Some(mut data) = self.data.take() {
                data.pop();
                self.ready.push_back(SseEvent { id, event, data });
            }
            return;
        }
        if line.starts_with(':') {
            return;
        }
        let (field, value) = match line.split_once(':') {
            Some((field, value)) => (field, value.strip_prefix(' ').unwrap_or(value)),
            None => (line.as_ref(), ""),
        };
        match field {
            "data" => {
                let data = self.data.get_or_insert_with(String::new);
                data.push_str(value);
                data.push('\n');
            }
            "id" if !value.contains('\0') => self.id = Some(value.to_owned()),
            "event" => self.event = Some(value.to_owned()),
            _ => {}
        }
    }
}

/// Parses an SSE byte stream into events. A failed chunk ends the stream with
/// its error.
pub(crate) fn sse_events<S>(chunks: S) -> BoxStream<'static, Result<SseEvent>>
where
    S: Stream<Item = Result<Bytes>> + Send + 'static,
{
    futures::stream::unfold(
        (Box::pin(chunks), Parser::default(), false),
        |(mut chunks, mut parser, mut done)| async move {
            loop {
                if let Some(event) = parser.ready.pop_front() {
                    return Some((Ok(event), (chunks, parser, done)));
                }
                if done {
                    return None;
                }
                match chunks.next().await {
                    Some(Ok(chunk)) => parser.feed(&chunk),
                    Some(Err(error)) => {
                        done = true;
                        return Some((Err(error), (chunks, parser, done)));
                    }
                    None => done = true,
                }
            }
        },
    )
    .boxed()
}

#[cfg(test)]
#[allow(clippy::unwrap_used, reason = "test assertions")]
mod tests {
    use super::*;

    async fn parse(chunks: &[&'static str]) -> Vec<SseEvent> {
        let chunks: Vec<Result<Bytes>> =
            chunks.iter().map(|chunk| Ok(Bytes::from_static(chunk.as_bytes()))).collect();
        let chunks = futures::stream::iter(chunks);
        sse_events(chunks).map(Result::unwrap).collect().await
    }

    fn event(id: Option<&str>, data: &str) -> SseEvent {
        SseEvent { id: id.map(str::to_owned), event: None, data: data.to_owned() }
    }

    #[tokio::test]
    async fn parses_events_split_across_chunks_and_line_endings() {
        let events = parse(&[
            ": keep-alive\n\n",
            "id: c1\ndata: {\"a\"",
            ":1}\r\n\r\ndata: first\rdata: second\r\r",
            "event: note\ndata:\ndata:x\n\n",
            "id: c3\n\ndata: unterminated",
        ])
        .await;
        assert_eq!(
            events,
            [
                event(Some("c1"), "{\"a\":1}"),
                event(None, "first\nsecond"),
                SseEvent { id: None, event: Some("note".into()), data: "\nx".into() },
            ]
        );
    }

    #[tokio::test]
    async fn a_failed_chunk_ends_the_stream_with_its_error() {
        let chunks = futures::stream::iter([
            Ok(Bytes::from_static(b"data: one\n\n")),
            Err(anyhow::anyhow!("reset")),
            Ok(Bytes::from_static(b"data: two\n\n")),
        ]);
        let items: Vec<_> = sse_events(chunks).collect().await;
        assert_eq!(items.len(), 2);
        assert_eq!(items[0].as_ref().unwrap().data, "one");
        assert!(items[1].is_err());
    }
}
