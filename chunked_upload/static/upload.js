"use strict";

// Upload a File in pieces. A dropped connection is retried with a growing pause; when the server answers 409 it
// says which piece it expects, and the upload continues from there. The upload id is kept in localStorage per
// file, so after a reload the same file continues where it stopped.
async function uploadFile(file, { base = "", token = "", onProgress = () => {} } = {}) {
  const headers = token ? { Authorization: "Bearer " + token } : {};
  const call = async (method, path, body, type = "application/json") => {
    const response = await fetch(base + path, { method, body, headers: { ...headers, "Content-Type": type } });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      data = { error: "HTTP " + response.status + " without a JSON answer" };
    }
    return { status: response.status, data };
  };
  const memory = `chunked-upload:${file.name}:${file.size}:${file.lastModified}`;
  let id = localStorage.getItem(memory), chunkSize = 0, index = 0, status, data;
  if (id) {
    ({ status, data } = await call("GET", `/uploads/${id}`));
    if (status === 200 && data.state === "ready") return data;
    if (status === 200 && data.state === "uploading" && data.size === file.size) {
      ({ chunk_size: chunkSize, next_index: index } = data);
    } else {
      id = null;
    }
  }
  if (!id) {
    ({ status, data } = await call("POST", "/uploads", JSON.stringify({ size: file.size, name: file.name })));
    if (status !== 201) throw new Error(data.error || "HTTP " + status);
    ({ id, chunk_size: chunkSize } = data);
    localStorage.setItem(memory, id);
  }
  let tries = 0, conflicts = 0;
  while (index * chunkSize < file.size) {
    const piece = file.slice(index * chunkSize, (index + 1) * chunkSize);
    try {
      ({ status, data } = await call("PUT", `/uploads/${id}/chunks/${index}`, piece, "application/octet-stream"));
    } catch (error) {
      ({ status, data } = { status: 0, data: { error: String(error) } });
    }
    if (status === 200) {
      index = data.next_index;
      tries = conflicts = 0;
      onProgress(data.received / file.size);
    } else if (status === 409 && "expected" in data && conflicts < 10) {
      index = data.expected;
      conflicts++;
    } else {
      if (++tries > 5) throw new Error(data.error || "HTTP " + status);
      await new Promise((done) => setTimeout(done, Math.min(30000, 1000 * 2 ** tries)));
      if ("expected" in data) index = data.expected;
    }
  }
  ({ status, data } = await call("POST", `/uploads/${id}/finish`));
  if (status !== 409) localStorage.removeItem(memory);  // finished or refused: nothing left to continue
  if (status !== 200) throw new Error(data.error || "HTTP " + status);
  return data;
}

const input = document.getElementById("file");
if (input) {
  const bar = document.getElementById("bar"), log = document.getElementById("log");
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    log.textContent = "Uploading " + file.name + " ...";
    try {
      const result = await uploadFile(file, { onProgress: (share) => { bar.value = share; } });
      const m = result.meta;
      log.textContent = `Done: ${m.width} x ${m.height}, ${m.duration} s, ${m.codec}\nSHA-256 ${m.sha256}`;
    } catch (error) {
      log.textContent = "Upload failed: " + error.message;
    }
  });
}
