// Service worker : affiche les notifications et exécute les boutons sans ouvrir l'app.
importScripts("/static/keystore.js");

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  const d = event.data ? event.data.json() : {};
  const opts = { body: d.body || "", data: d, icon: "/static/icon.svg", badge: "/static/icon.svg", tag: d.kind };
  if (d.kind === "ask") {
    opts.actions = [
      { action: "pay", title: "✅ Payer" },
      { action: "skip", title: "⏸ Non, pause" },
    ];
    opts.requireInteraction = true;
    opts.tag = "ask-" + (d.token || "").slice(0, 16);
  }
  if (d.kind === "urgent") {
    opts.requireInteraction = true;   // reste affichée tant qu'on ne la ferme pas
    opts.vibrate = [400, 150, 400, 150, 400];
    opts.tag = "urgent";
    opts.renotify = true;
  }
  const title = d.kind === "urgent" ? "🚨 " + d.title : d.title || "Stationnement";
  event.waitUntil(self.registration.showNotification(title, opts));
});

async function confirmPay(d) {
  const body = { token: d.token };
  if (d.mode === "max") {
    body.device_key = await KeyStore.get();
    if (!body.device_key) {
      return self.registration.showNotification("🚨 Clé absente sur cet appareil", {
        body: "Paie dans l'app PayByPhone, puis reconnecte-toi sur le site depuis cet appareil.",
        requireInteraction: true, data: { url: "https://m.paybyphone.com/" },
      });
    }
  }
  let msg;
  try {
    const r = await fetch("/api/weeks/confirm", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "Erreur");
    msg = {
      done: "Ticket payé ✅", covered: "Déjà couvert, rien n'a été payé",
      paying: "Paiement déjà en cours", failed: "Échec : paie dans l'app PayByPhone",
      queued: "Paiement lancé ⏳ Tu recevras une confirmation dans quelques minutes",
      bad_key: "Clé de sécurité incorrecte sur cet appareil : reconnecte-toi sur le site",
      needs_device: "Confirme depuis l'appareil enregistré",
    }[j.state] || "Réponse : " + j.state;
  } catch (e) {
    msg = "🚨 " + e.message;
  }
  return self.registration.showNotification("Stationnement", { body: msg, data: { url: "/dashboard" } });
}

self.addEventListener("notificationclick", (event) => {
  const d = event.notification.data || {};
  event.notification.close();
  if (event.action === "pay") return event.waitUntil(confirmPay(d));
  if (event.action === "skip") return event.waitUntil(self.clients.openWindow("/pause#" + d.token));
  const url = d.kind === "ask" ? "/dashboard" : d.url || "/dashboard";
  event.waitUntil(self.clients.openWindow(url));
});
