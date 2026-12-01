# Context boundary

- Role: pure output adapter implementing `DistOutputAdapterPort`.
- Owns: A2A artifact parts, stable artifact identity and append formatting; measurement of strict terminal SDK frames.
- Consumes: neutral distributed model and output port; emits A2A artifact JSON.
- Does not own: persistence, payload reads, business projection, admission, task lifecycle,
  HTTP routing, transport delivery or runtime assembly.
- Callers: `WorkerOutputReader` through the injected output port; strict archive/reducer preflight through the host-injected public projection validator.
- [Encoding, source limitations and verification](README.md).
