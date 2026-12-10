// Clé d'appareil du mode « sécurité maximale ».
// Stockée UNIQUEMENT dans le navigateur (IndexedDB). Partagée entre la page et le service worker.
const KeyStore = (() => {
  const DB = "stationauto", STORE = "keys", ID = "device";
  function open() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB, 1);
      req.onupgradeneeded = () => req.result.createObjectStore(STORE);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  async function tx(mode, fn) {
    const db = await open();
    return new Promise((resolve, reject) => {
      const t = db.transaction(STORE, mode);
      const r = fn(t.objectStore(STORE));
      t.oncomplete = () => resolve(r && r.result);
      t.onerror = () => reject(t.error);
    });
  }
  function b64url(bytes) {
    let s = "";
    bytes.forEach((b) => (s += String.fromCharCode(b)));
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  return {
    // Génère une nouvelle clé de 256 bits et la garde sur cet appareil
    async create() {
      const key = b64url(crypto.getRandomValues(new Uint8Array(32)));
      await tx("readwrite", (s) => s.put(key, ID));
      return key;
    },
    get: () => tx("readonly", (s) => s.get(ID)),
    clear: () => tx("readwrite", (s) => s.delete(ID)),
  };
})();
self.KeyStore = KeyStore;
