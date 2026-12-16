import type { HttpInput } from "../contracts.js";
import { runtimeValidation } from "../errors.js";

/** Run before claiming a write as well as when serializing the multipart request. */
export function validateRuntimeUpload({ body, upload }: Pick<HttpInput, "body" | "upload">): void {
  if (body !== undefined || !upload || typeof upload.targetPath !== "string" || !upload.targetPath
    || typeof upload.content !== "string") {
    runtimeValidation("invalid_runtime_upload", "Use upload.targetPath and upload.content for file uploads. Omit body.");
  }
  if (Buffer.byteLength(upload.content) > 2 * 1024 * 1024) {
    runtimeValidation("invalid_runtime_upload", "upload.content exceeds 2 MiB");
  }
  if (upload.filename !== undefined && typeof upload.filename !== "string"
    || upload.encoding !== undefined && !["utf8", "base64"].includes(upload.encoding)) {
    runtimeValidation("invalid_runtime_upload", "Use a string filename and utf8 or base64 encoding");
  }
  const fields = upload.fields;
  if (fields !== undefined && (!fields || typeof fields !== "object" || Array.isArray(fields)
    || Object.entries(fields).some(([key, value]) => key === "file" || key === "target_path" || typeof value !== "string"))) {
    runtimeValidation("invalid_runtime_upload", "upload.fields accepts string values only and cannot override file or target_path");
  }
}

/** Same multipart file contract as the existing Engine filesystem and local-package adapters. */
export function runtimeHttpBody(input: HttpInput, headers: Record<string, string>): BodyInit | undefined {
  if (!input.upload) return input.body === undefined ? undefined : JSON.stringify(input.body);
  validateRuntimeUpload(input);
  const form = new FormData();
  for (const key of Object.keys(headers)) if (key.toLowerCase() === "content-type") delete headers[key];
  const data = input.upload.encoding === "base64" ? Buffer.from(input.upload.content, "base64") : input.upload.content;
  form.set("file", new Blob([data]), input.upload.filename ?? "recovery.txt");
  form.set("target_path", input.upload.targetPath);
  for (const [key, value] of Object.entries(input.upload.fields ?? {})) {
    form.set(key, value);
  }
  return form;
}
