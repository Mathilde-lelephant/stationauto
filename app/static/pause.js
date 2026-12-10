// Page « Non, pause » : choisir le lundi de reprise. Le jeton vient du fragment d'URL.
const token = location.hash.slice(1);
const sel = document.getElementById("resume"), err = document.getElementById("error");
const fmt = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });

async function post(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || "Erreur");
  return j;
}

post("/api/weeks/info", { token }).then((info) => {
  document.getElementById("week").textContent = fmt(info.monday) + " (" + info.plate + ")";
  info.options.forEach((iso) => sel.add(new Option(fmt(iso), iso)));
  document.getElementById("form").hidden = false;
}).catch((e) => { err.textContent = e.message; err.hidden = false; });

document.getElementById("form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const r = await post("/api/weeks/skip", { token, resume: sel.value });
    document.getElementById("form").hidden = true;
    document.getElementById("done").textContent = "Semaine sautée. Reprise le " + fmt(r.resume) + " : la question reviendra la veille.";
    document.getElementById("done").hidden = false;
  } catch (e) { err.textContent = e.message; err.hidden = false; }
});
