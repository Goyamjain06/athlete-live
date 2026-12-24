// The server sends something at least every 5 seconds, so 12 means it is gone.
const SILENCE_LIMIT_MS = 12000;
const MAX_RETRY_MS = 10000;
// The server's close code for an athlete that does not exist.
const UNKNOWN_ATHLETE = 4404;

// Keeps a WebSocket open and calls onMessage for every message. onChange runs after
// each message, after each lost connection, and once a second so that ages move.
export function connect(path, onMessage, onChange) {
  // refused means the server will never accept this path, so there are no retries.
  const connection = { connected: false, refused: false, retryText };
  let socket = null;
  let failures = 0;
  let lastMessageAt = 0;
  let retryAt = 0;

  function open() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}${path}`);
    socket.onmessage = (event) => {
      connection.connected = true;
      failures = 0;
      lastMessageAt = performance.now();
      onMessage(JSON.parse(event.data));
      onChange();
    };
    socket.onclose = (event) => lose(event.code === UNKNOWN_ATHLETE);
    lastMessageAt = performance.now();
  }

  function lose(refused) {
    // The old socket may still report its own close later; that must not count twice.
    socket.onmessage = null;
    socket.onclose = null;
    socket.close();
    socket = null;
    connection.connected = false;
    connection.refused = refused;

    if (!refused) {
      const ceiling = Math.min(MAX_RETRY_MS, 1000 * 2 ** failures);
      const delay = ceiling / 2 + Math.random() * (ceiling / 2);
      failures += 1;
      retryAt = performance.now() + delay;
      setTimeout(open, delay);
    }
    onChange();
  }

  function retryText() {
    if (connection.connected || connection.refused) return "";
    if (socket) return "Connecting";
    return `Retry in ${Math.ceil((retryAt - performance.now()) / 1000)} s`;
  }

  setInterval(() => {
    if (socket && performance.now() - lastMessageAt > SILENCE_LIMIT_MS) lose(false);
    else onChange();
  }, 1000);
  open();
  return connection;
}
