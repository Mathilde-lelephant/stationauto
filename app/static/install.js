// Bouton « Ajouter à l'écran d'accueil ».
// - Chrome / Edge / Samsung Internet (Android, ordinateur) : vraie fenêtre d'installation (beforeinstallprompt).
// - iPhone / iPad : aucune API n'existe, on affiche les gestes à faire dans le menu Partager.
// - Déjà installée (ouverte depuis l'icône) : rien n'est affiché.
(() => {
  const box = document.getElementById("install");
  const btn = document.getElementById("install-btn");
  const guide = document.getElementById("ios-guide");
  if (!box || !btn) return;

  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) ||
              (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);   // iPad récent
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js", { scope: "/" });
  if (standalone) return;

  let deferred = null;
  const show = () => { box.hidden = false; };
  const hide = () => { box.hidden = true; if (guide) guide.hidden = true; };

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();            // on garde la fenêtre pour notre bouton
    deferred = e;
    show();
  });
  window.addEventListener("appinstalled", hide);

  if (ios) {
    box.classList.add("ios");
    show();
  }

  btn.addEventListener("click", async () => {
    if (deferred) {
      deferred.prompt();
      const { outcome } = await deferred.userChoice;
      deferred = null;
      if (outcome === "accepted") hide();
      return;
    }
    if (ios && guide) {
      guide.hidden = !guide.hidden;
      if (!guide.hidden) guide.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  });
  document.getElementById("ios-guide-close")?.addEventListener("click", () => { guide.hidden = true; });
})();
