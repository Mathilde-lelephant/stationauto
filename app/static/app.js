// Page de connexion et tableau de bord.
const $ = (s) => document.querySelector(s);

async function api(path, body) {
  const r = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || j.error || "Erreur " + r.status);
  return j;
}

function b64ToBytes(b64) {
  const s = atob(b64.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (b64.length % 4)) % 4));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}

// Inscrit cet appareil aux notifications push. Retourne l'abonnement (ou lève une erreur lisible).
async function subscribePush(vapid) {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error("Ce navigateur ne gère pas les notifications. Sur iPhone : Partager → « Sur l'écran d'accueil », puis ouvre l'app depuis l'icône.");
  }
  const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  await navigator.serviceWorker.ready;
  const perm = await Notification.requestPermission();
  if (perm !== "granted") throw new Error("Autorise les notifications : c'est par là que passent les questions et les alertes.");
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(vapid) });
  return sub.toJSON();
}

function showError(el, e) {
  el.textContent = e.message || String(e);
  el.hidden = false;
}

// ---------------------------------------------------------------- connexion
const form = $("#connect");
if (form) {
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const err = $("#error"), btn = form.querySelector("button");
    err.hidden = true;
    btn.disabled = true;
    btn.textContent = "Connexion à PayByPhone…";
    const data = new FormData(form);
    const mode = data.get("mode");
    try {
      const push = await subscribePush(form.dataset.vapid);
      const body = {
        login: data.get("login"), password: data.get("password"), plate: data.get("plate"), mode, push,
        terms: data.get("terms") === "on",
      };
      if (mode === "max") body.device_key = await KeyStore.create();
      form.querySelector("[name=password]").value = "";
      await api("/api/connect", body);
      location.href = "/dashboard";
    } catch (e) {
      showError(err, e);
      btn.disabled = false;
      btn.textContent = "Activer";
    }
  });
}

// ---------------------------------------------------------------- tableau de bord
const dash = $("#dashboard");
if (dash) {
  const msg = $("#msg");
  const act = async (fn, ok, delay = 800) => {
    try { const m = await fn(); msg.textContent = m || ok; msg.hidden = false; setTimeout(() => location.reload(), delay); }
    catch (e) { showError(msg, e); }
  };
  navigator.serviceWorker && navigator.serviceWorker.register("/sw.js", { scope: "/" });

  const payBtn = $("#pay-week");
  payBtn?.addEventListener("click", () => act(async () => {
    payBtn.disabled = true;
    const body = { token: payBtn.dataset.token };
    if (dash.dataset.mode === "max") {
      body.device_key = await KeyStore.get();
      if (!body.device_key) {
        payBtn.disabled = false;
        throw new Error("La clé de sécurité n'est pas sur cet appareil : confirme depuis l'appareil d'inscription.");
      }
    }
    try {
      const r = await api("/api/weeks/confirm", body);
      return {
        queued: "Paiement lancé. Tu recevras la confirmation dans quelques minutes.",
        done: "Ticket payé ✅", covered: "Déjà couvert, rien n'a été payé.",
        paying: "Paiement déjà en cours.", failed: "Échec : paie dans l'app PayByPhone.",
      }[r.state] || "Réponse : " + r.state;
    } catch (e) { payBtn.disabled = false; throw e; }
  }, "", 4000));

  $("#test")?.addEventListener("click", () => act(async () => {
    const r = await api("/api/push/test");
    if (!r.total) throw new Error("Aucun appareil abonné : clique sur « Activer sur cet appareil ».");
    if (!r.sent) throw new Error("L'envoi a échoué sur tous les appareils. Le détail est dans les logs du serveur.");
    return r.sent === r.total ? `Envoyée à ${r.sent} appareil${r.sent > 1 ? "s" : ""}`
                              : `Envoyée à ${r.sent} appareil(s) sur ${r.total}`;
  }, "Notification envoyée"));
  $("#subscribe")?.addEventListener("click", () => act(async () => {
    await api("/api/push/subscribe", await subscribePush(dash.dataset.vapid));
  }, "Notifications activées sur cet appareil"));
  $("#zone")?.addEventListener("change", (e) => act(() => api("/api/settings/zone", { location_id: e.target.value }), "Zone modifiée"));
  $("#pause")?.addEventListener("click", () => act(() => api("/api/pause", { resume: null }), "En pause"));
  $("#resume")?.addEventListener("click", () => act(() => api("/api/resume"), "Reprise activée"));
  const go = (path) => async () => {
    try { const r = await api(path); location.href = r.url; } catch (e) { showError(msg, e); }
  };
  $("#subscribe-plan")?.addEventListener("click", go("/api/billing/checkout"));
  $("#manage-plan")?.addEventListener("click", go("/api/billing/portal"));
  $("#logout")?.addEventListener("click", async () => { await api("/api/logout"); location.href = "/"; });
  $("#delete")?.addEventListener("click", async () => {
    if (!confirm("Supprimer ton compte ? L'abonnement est résilié immédiatement, le jeton chiffré et l'historique sont effacés.")) return;
    try { await api("/api/account/delete"); } catch (e) { showError(msg, e); return; }
    await KeyStore.clear();
    location.href = "/";
  });
  if (dash.dataset.mode === "max") {
    KeyStore.get().then((k) => { if (!k) $("#nokey").hidden = false; });
  }
}
