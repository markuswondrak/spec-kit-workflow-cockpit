import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { FrameDecoder, SOCKET_NAME, SUPPORTED_PROTOCOL_VERSION } from "../../../workflow_cockpit/integrations/pi/host_protocol.ts";

export type FakeHostReply =
  | { ok: true; result: Record<string, unknown>; protocol_version?: number }
  | { ok: false; error: Record<string, unknown>; protocol_version?: number };

export type FakeHostServer = {
  root: string;
  socketPath: string;
  requests: Array<{ id: string; op: string; args?: Record<string, unknown> }>;
  connectionCount: () => number;
  pushEvent: (event: Record<string, unknown>) => void;
  close: () => Promise<void>;
};

export async function startFakeHost(
  handler: (op: string, args: Record<string, unknown>) => FakeHostReply,
): Promise<FakeHostServer> {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ck-h-"));
  fs.mkdirSync(path.join(root, ".specify"), { recursive: true });
  const socketPath = path.join(root, SOCKET_NAME);
  const requests: Array<{ id: string; op: string; args?: Record<string, unknown> }> = [];
  const sockets = new Set<net.Socket>();
  let totalConnections = 0;

  const server = net.createServer((sock) => {
    totalConnections += 1;
    sockets.add(sock);
    const decoder = new FrameDecoder();
    sock.on("data", (chunk) => {
      for (const frame of decoder.feed(chunk)) {
        if ("oversized" in frame) continue;
        const msg = JSON.parse(frame.line) as {
          id: string;
          op: string;
          args?: Record<string, unknown>;
        };
        requests.push(msg);
        const reply = handler(msg.op, msg.args ?? {});
        const wire = {
          id: msg.id,
          ...reply,
          protocol_version: reply.protocol_version ?? SUPPORTED_PROTOCOL_VERSION,
        };
        sock.write(`${JSON.stringify(wire)}\n`);
      }
    });
    sock.on("close", () => sockets.delete(sock));
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(socketPath, resolve);
  });

  return {
    root,
    socketPath,
    requests,
    connectionCount: () => totalConnections,
    pushEvent(event: Record<string, unknown>) {
      const payload = `${JSON.stringify({ protocol_version: SUPPORTED_PROTOCOL_VERSION, ...event })}\n`;
      for (const sock of sockets) {
        sock.write(payload);
      }
    },
    async close() {
      for (const sock of sockets) sock.destroy();
      await new Promise<void>((resolve) => server.close(() => resolve()));
      fs.rmSync(root, { recursive: true, force: true });
    },
  };
}
