// Espace d'administration : connexion et actions sur un compte (JSON uniquement).
(() => {
  const $ = (s) => document.querySelector(s);
  const post = async (url, body) => {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                 body: JSON.stringify(body || {}), credentials: "same-origin" });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `Erreur ${r.status}`);
    return data;
  };
  const show = (el, text) => { if (el) { el.textContent = text; el.hidden = false; } };

  const login = $("#admin-login");
  login?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = login.querySelector("button");
    btn.disabled = true;
    try {
      await post("/admin/api/login", { password: $("#admin-password").value });
      location.reload();
    } catch (err) { show($("#admin-error"), err.message); btn.disabled = false; }
  });

  $("#admin-logout")?.addEventListener("click", async () => {
    await post("/admin/api/logout").catch(() => {});
    location.href = "/admin";
  });

  const box = $("#admin-user");
  if (!box) return;
  const uid = box.dataset.uid;
  box.querySelectorAll("button[data-action]").forEach((btn) => btn.addEventListener("click", async () => {
    const body = { action: btn.dataset.action };
    if (btn.dataset.confirm && !confirm(btn.dataset.confirm)) return;
    if (body.action === "pause") {
      const v = prompt("Lundi de reprise (AAAA-MM-JJ), ou laisse vide pour une pause sans fin :", "");
      if (v === null) return;
      if (v.trim()) body.until = v.trim();
    }
    $("#admin-error").hidden = true;
    btn.disabled = true;
    try {
      const r = await post(`/admin/api/utilisateur/${uid}`, body);
      show($("#admin-msg"), r.message || "Fait");
      setTimeout(() => { location.href = r.deleted ? "/admin" : location.pathname; }, 1200);
    } catch (err) { show($("#admin-error"), err.message); btn.disabled = false; }
  }));
})();
