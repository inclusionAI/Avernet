import { connect } from "./connection.ts";
import { createPi } from "./pi.ts";
import { player } from "./player.ts";

async function main() {
  const { BCS_ORIGIN, PI_PLAYER_PROVIDER, PI_PLAYER_MODEL, PI_PLAYER_API_KEY, PI_PLAYER_BASE_URL } = process.env;
  if (!BCS_ORIGIN || !PI_PLAYER_MODEL) throw Error("Missing configuration");
  const url = new URL(BCS_ORIGIN);
  if (url.origin !== BCS_ORIGIN || !["http:", "https:"].includes(url.protocol)) throw Error("Invalid origin");
  if (url.protocol === "http:" && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
    throw Error("Remote BCN requires HTTPS");
  }
  const stop = new AbortController();
  for (const signal of ["SIGINT", "SIGTERM"]) process.once(signal, () => stop.abort());
  const provider = PI_PLAYER_BASE_URL ? "undercover-local" : PI_PLAYER_PROVIDER;
  if (!provider) throw Error("Missing provider");
  const pi = await createPi(provider, PI_PLAYER_MODEL, PI_PLAYER_API_KEY, PI_PLAYER_BASE_URL);
  try {
    const name = process.env.PI_PLAYER_NAME || "Pi 玩家小派";
    await connect({
      origin: url.origin, state: ".state/identity.json", name,
      onReady: () => console.info("BCN V3 ready:", name),
    }, player(pi.decide), stop.signal);
  } finally {
    await pi.close();
  }
}

main().catch(() => {
  console.error("Player stopped. Check model, credentials, BCN V3 and .state/identity.json.");
  process.exitCode = 1;
});
