/* ==========================================================================
   SANCTIONS RADAR — logique de l'interface
   JavaScript natif, aucun cadriciel, aucune etape de build.
   ========================================================================== */

const SAT = 1e8;                       // 1 bitcoin = 100 000 000 satoshis
const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

/* --- Securite d'affichage -------------------------------------------------
   Les adresses et les noms viennent de la base. Ils ne devraient jamais
   contenir de balises, mais on ne construit pas du HTML avec des donnees non
   echappees : c'est la faute qui ouvre les injections. */
const echapper = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const btc = (satoshis) => (Number(satoshis || 0) / SAT).toFixed(8);
const nombre = (n) => Number(n || 0).toLocaleString("fr-FR");
const court = (txid, n = 16) => txid ? `${txid.slice(0, n)}…${txid.slice(-8)}` : "";

/* --- Appel a l'API --------------------------------------------------------
   Une seule porte d'entree : toute erreur reseau ou applicative remonte ici
   sous forme d'exception avec un message lisible par un humain. */
async function api(chemin, params = {}) {
  const url = new URL(chemin, location.origin);
  for (const [cle, valeur] of Object.entries(params)) {
    if (valeur !== undefined && valeur !== null && valeur !== "") {
      url.searchParams.set(cle, valeur);
    }
  }
  let reponse;
  try {
    reponse = await fetch(url, { headers: { Accept: "application/json" } });
  } catch {
    throw new Error("Le serveur ne répond pas. Vérifiez que le service tourne.");
  }
  const charge = await reponse.json().catch(() => ({}));
  if (!reponse.ok) throw new Error(charge.erreur || `Erreur HTTP ${reponse.status}`);
  return charge;
}

/* ==========================================================================
   NAVIGATION
   ========================================================================== */
const chargeurs = {};        // vue -> fonction de chargement
let vueCourante = "verification";

function montrerVue(nom) {
  vueCourante = nom;
  $$(".onglet").forEach((o) => o.classList.toggle("actif", o.dataset.vue === nom));
  $$(".vue").forEach((v) => v.classList.toggle("active", v.id === `vue-${nom}`));
  chargeurs[nom]?.();
}

$$(".onglet").forEach((onglet) =>
  onglet.addEventListener("click", () => montrerVue(onglet.dataset.vue)));

/* ==========================================================================
   BANDEAU D'ÉTAT
   Tous les chiffres viennent de la base. Aucune valeur figée.
   ========================================================================== */
async function rafraichirEtat() {
  try {
    const e = await api("/api/etat");
    $("#etat-debit").textContent = e.debit_tx_s ?? "—";
    $("#etat-p95").textContent = e.latence_p95_ms ?? "—";
    $("#etat-surveillees").textContent = nombre(e.btc_surveillees);
    $("#badge-dossiers").textContent = e.dossiers_ouverts || "";
    $("#pastille").classList.add("vivant");
  } catch {
    $("#pastille").classList.remove("vivant");
  }
}

/* ==========================================================================
   VUE 1 — VÉRIFICATION
   ========================================================================== */
const CONSIGNES = {
  REFUS:       ["v-refus",     "N'ENCAISSEZ PAS. Transaction interdite par la loi."],
  ALERTE:      ["v-alerte",    "Blocage recommandé · déclaration de soupçon."],
  VIGILANCE:   ["v-vigilance", "Encaissement possible, enquête requise."],
  RIEN_TROUVE: ["v-ok",        "Aucun lien détecté. Encaissement possible."],
  INDETERMINE: ["",            "Vérification impossible. Ne décidez pas seul."],
};
const MOTS = { RIEN_TROUVE: "RIEN TROUVÉ", INDETERMINE: "INDÉTERMINÉ" };

async function verifier(adresse) {
  const zone = $("#resultat");
  const bouton = $("#bouton-verifier");
  zone.innerHTML = `<div class="chargement">Vérification en cours…</div>`;
  bouton.disabled = true;

  try {
    const v = await api("/api/verifier", { adresse });
    const [classe, consigne] = CONSIGNES[v.verdict] || ["", ""];
    const mot = MOTS[v.verdict] || v.verdict;

    const champs = [
      v.part_contaminee_pourcent
        ? ["Part contaminée", `${v.part_contaminee_pourcent.toFixed(2)} %`, true] : null,
      v.saut !== null && v.saut !== undefined
        ? ["Distance", `${v.saut} virement${v.saut > 1 ? "s" : ""}`, true] : null,
      v.detenteur ? ["Entité", echapper(v.detenteur), false] : null,
      ["Temps de réponse", `${v.duree_ms} ms · niveau ${v.niveau_atteint}`, false],
    ].filter(Boolean);

    zone.innerHTML = `
      <section class="verdict ${classe}" aria-live="polite">
        <div class="verdict-tete">
          <div>
            <div class="verdict-mot">${echapper(mot)}</div>
            <div class="verdict-consigne">${echapper(consigne)}</div>
          </div>
        </div>
        <div class="verdict-corps">
          <dl class="champs">
            ${champs.map(([t, val, gros]) => `
              <div class="champ"><dt>${t}</dt>
              <dd class="${gros ? "gros mono" : ""}">${val}</dd></div>`).join("")}
          </dl>
          <p class="motif">${echapper(v.motif)}</p>
        </div>
      </section>
      <div id="zone-chaine"></div>`;

    if (v.verdict !== "RIEN_TROUVE" && v.verdict !== "INDETERMINE") {
      chargerChaine(adresse);
    }
  } catch (erreur) {
    zone.innerHTML = `<div class="erreur">${echapper(erreur.message)}</div>`;
  } finally {
    bouton.disabled = false;
  }
}

async function chargerChaine(adresse) {
  const zone = $("#zone-chaine");
  if (!zone) return;
  try {
    const d = await api("/api/chaine", { adresse });
    const chemin = d.chemins?.[0];
    if (!chemin) { zone.innerHTML = ""; return; }

    const etapes = chemin.etapes || [];
    const adresses = etapes.filter((e) => e.type === "adresse");
    const virements = etapes.filter((e) => e.type === "transaction");

    zone.innerHTML = `
      <section class="chaine">
        <h2 class="titre-section">Le chemin de l'argent</h2>
        ${adresses.map((a, i) => {
          const dernier = i === adresses.length - 1;
          const part = Number(a.part || 0);
          const tx = virements[i];
          return `
          <div class="maillon">
            <div class="rail">
              <span class="noeud ${i === 0 ? "source" : dernier ? "cible" : ""}"></span>
              ${dernier ? "" : `<span class="fil"></span>`}
            </div>
            <div class="contenu"${dernier ? ' style="padding-bottom:0"' : ""}>
              <div class="adresse">${echapper(a.valeur)}</div>
              <div class="meta">
                ${a.detenteur ? `<span class="entite-nom">${echapper(a.detenteur)}</span>
                  <span class="etiquette e-officielle">LISTE OFAC</span>` : ""}
                <span class="part ${part >= 99.99 ? "pleine" : ""}">${part.toFixed(2)} %</span>
                <span>${i === 0 ? "origine" : dernier ? "l'adresse vérifiée" : `saut ${i}`}</span>
              </div>
              ${tx ? `<div class="virement">
                <span class="txid">${echapper(court(tx.valeur, 20))}</span>
                <a href="https://blockstream.info/tx/${encodeURIComponent(tx.valeur)}"
                   target="_blank" rel="noopener noreferrer">vérifier sur blockstream ↗</a>
              </div>` : ""}
            </div>
          </div>`;
        }).join("")}
        <div class="bilan">
          <span>chemin <b>${chemin.sauts}</b> virement${chemin.sauts > 1 ? "s" : ""}</span>
          ${d.contamination ? `<span>valeur contaminée
            <b>${btc(d.contamination.valeur_contaminee_satoshi)} BTC</b></span>` : ""}
          <span>chemins trouvés <b>${d.nombre_chemins}</b></span>
        </div>
      </section>`;
  } catch {
    zone.innerHTML = "";   // la chaîne est un complément : son absence n'est pas une erreur
  }
}

$("#formulaire").addEventListener("submit", (e) => {
  e.preventDefault();
  const adresse = $("#saisie").value.trim();
  if (adresse) verifier(adresse);
});
$$(".lien-exemple").forEach((b) => b.addEventListener("click", () => {
  $("#saisie").value = b.dataset.adresse;
  verifier(b.dataset.adresse);
}));

/* ==========================================================================
   VUE 2 — DOSSIERS ET ALERTES EN DIRECT
   ========================================================================== */
const STATUTS = { nouvelle: "Nouvelle", en_cours: "En cours", classee: "Classée" };

let dossiersTous = false;

chargeurs.dossiers = async () => {
  const zone = $("#liste-dossiers");
  try {
    const d = await api("/api/dossiers",
      { limite: 20, tous: dossiersTous ? "1" : "" });
    if (!d.dossiers.length) {
      // Message précis plutôt que « aucun dossier » : un dossier classé
      // existant mais masqué est la cause la plus fréquente, et la plus
      // déroutante.
      zone.innerHTML = d.total_classes
        ? `<div class="vide">Aucun dossier à traiter.<br>
             <strong>${d.total_classes} dossier(s) classé(s)</strong> —
             cliquez sur « Tous, y compris classés » pour les voir.</div>`
        : `<div class="vide">Aucun dossier. Lancez la démonstration :
             <code class="mono">demo_phase2.py --reinitialiser --rejeu</code></div>`;
    } else {
      zone.innerHTML = d.dossiers.map((dos) => `
        <article class="dossier g-${echapper(dos.gravite)}"
                 style="${dos.statut === "classee" ? "opacity:.6" : ""}">
          <div>
            <h3>${echapper(dos.entite)}
              <span class="gravite">${echapper(dos.gravite)}</span></h3>
            <div class="chiffres">
              <span>alertes <b>${dos.nb_alertes}</b></span>
              <span>valeur exposée <b>${btc(dos.valeur_exposee_satoshi)} BTC</b></span>
              <span>adresses <b>${(dos.adresses || []).length}</b></span>
              <span>statut <b>${STATUTS[dos.statut] || dos.statut}</b></span>
            </div>
          </div>
          <div class="actions">
            ${Object.entries(STATUTS).map(([cle, libelle]) => `
              <button data-dossier="${echapper(dos.dossier_id)}" data-statut="${cle}"
                class="${dos.statut === cle ? "courant" : ""}">${libelle}</button>`).join("")}
          </div>
        </article>`).join("");

      $$("#liste-dossiers .actions button").forEach((b) =>
        b.addEventListener("click", async () => {
          try {
            await api("/api/dossier/statut",
              { dossier: b.dataset.dossier, statut: b.dataset.statut });
            chargeurs.dossiers();
            rafraichirEtat();
          } catch (e) { alert(e.message); }
        }));
    }
    chargerAlertes();
  } catch (erreur) {
    zone.innerHTML = `<div class="erreur">${echapper(erreur.message)}</div>`;
  }
};

$("#filtre-ouverts").addEventListener("click", () => {
  dossiersTous = false;
  $("#filtre-ouverts").classList.add("actif");
  $("#filtre-tous").classList.remove("actif");
  chargeurs.dossiers();
});
$("#filtre-tous").addEventListener("click", () => {
  dossiersTous = true;
  $("#filtre-tous").classList.add("actif");
  $("#filtre-ouverts").classList.remove("actif");
  chargeurs.dossiers();
});

function ligneAlerte(a, nouvelle = false) {
  const n = (a.correspondances || []).length;
  return `
    <article class="alerte-ligne g-${echapper(a.gravite)}${nouvelle ? " nouvelle" : ""}">
      <span class="gravite">${echapper(a.gravite)}</span>
      <div>
        <div class="sens">${echapper(a.sens)}</div>
        <div class="detail">${echapper(court(a.txid, 22))} ·
          ${n} adresse${n > 1 ? "s" : ""} touchée${n > 1 ? "s" : ""} ·
          ${echapper(a.statut_confirmation || "")}</div>
      </div>
      <div class="valeur">${btc(a.valeur_exposee_satoshi)} BTC</div>
    </article>`;
}

async function chargerAlertes() {
  const zone = $("#flux-alertes");
  try {
    const d = await api("/api/alertes", { limite: 15 });
    zone.innerHTML = d.alertes.length
      ? d.alertes.map((a) => ligneAlerte(a)).join("")
      : `<div class="vide">Aucune alerte. Lancez la démonstration :
         <code class="mono">demo_phase2.py</code></div>`;
  } catch (erreur) {
    zone.innerHTML = `<div class="erreur">${echapper(erreur.message)}</div>`;
  }
}

/* --- Flux d'evenements ----------------------------------------------------
   Une connexion HTTP maintenue ouverte sur laquelle le serveur pousse les
   nouvelles alertes. Pas de rechargement, pas de sondage cote navigateur. */
function connecterFlux() {
  const source = new EventSource("/api/flux");

  source.addEventListener("open", () => {
    $("#point-flux").className = "point vivant";
    $("#etat-flux").textContent = "flux connecté";
  });
  source.addEventListener("error", () => {
    $("#point-flux").className = "point mort";
    $("#etat-flux").textContent = "flux interrompu";
    // EventSource se reconnecte seul : on ne le ferme pas.
  });
  source.addEventListener("alerte", (e) => {
    const alerte = JSON.parse(e.data);
    const zone = $("#flux-alertes");
    if (!zone) return;
    if (zone.querySelector(".vide")) zone.innerHTML = "";
    zone.insertAdjacentHTML("afterbegin", ligneAlerte(alerte, true));
    [...zone.children].slice(20).forEach((n) => n.remove());
    if (vueCourante === "dossiers") chargeurs.dossiers();
  });
  source.addEventListener("dossiers", (e) => {
    $("#badge-dossiers").textContent = JSON.parse(e.data).ouverts || "";
  });
}

/* ==========================================================================
   VUE 3 — GRAPHE
   Plan radial 2D par defaut. La 3D est chargee a la demande, jamais avant.
   ========================================================================== */
let donneesGraphe = null;
let moduleTrois = null;
let mode = "2d";

const COULEURS = {
  sanctionnee: "#ff3b30",
  entite:      "#9b6dff",
  forte:       "#ff8f0a",
  moyenne:     "#d9b02b",
  faible:      "#575e6a",
};

function categorie(n) {
  if (n.sanctionnee) return "sanctionnee";
  if (n.meme_entite_que) return "entite";
  if (n.part >= 0.5) return "forte";
  if (n.part >= 0.001) return "moyenne";
  return "faible";
}

/* --- Cycle de vie de la toile ---------------------------------------------
   Une toile HTML ne peut recevoir qu'UN SEUL type de contexte pendant toute sa
   vie. Une fois qu'on y a demandé un contexte « 2d », WebGL ne peut plus s'y
   installer — et inversement. Basculer entre le plan radial et le volume 3D
   exige donc de remplacer l'élément, pas seulement d'effacer son contenu.

   Panne rencontrée le 31/07/2026 : « Canvas has an existing context of a
   different type ». Le remplacement est centralisé ici pour qu'aucun des deux
   modes n'ait à s'en soucier. */
function toileNeuve() {
  const ancienne = $("#toile");
  const neuve = document.createElement("canvas");
  neuve.id = "toile";
  neuve.setAttribute("aria-label", "Graphe de contamination");
  ancienne.replaceWith(neuve);
  brancherInfobulle(neuve);
  return neuve;
}

chargeurs.graphe = async () => {
  if (!donneesGraphe) {
    try {
      donneesGraphe = await api("/api/graphe", { limite: 200 });
    } catch (erreur) {
      $("#legende-graphe").textContent = erreur.message;
      return;
    }
  }
  if (mode === "2d") {
    $("#legende-graphe").textContent =
      `${donneesGraphe.noeuds.length} adresses les plus contaminées sur `
      + `${nombre(donneesGraphe.total_contaminations)} — `
      + `${donneesGraphe.aretes.length} liens · survolez un point`;
    dessiner2D(toileNeuve());
  } else {
    dessiner3D();
  }
};

/* --- Plan radial : un anneau par saut -------------------------------------
   Choix de lecture : la distance a une adresse sanctionnee devient la
   distance au centre. Sans occlusion, contrairement a la 3D. */
function positions2D(largeur, hauteur) {
  const parSaut = new Map();
  donneesGraphe.noeuds.forEach((n) => {
    const s = n.saut ?? 0;
    if (!parSaut.has(s)) parSaut.set(s, []);
    parSaut.get(s).push(n);
  });

  const sautMax = Math.max(...parSaut.keys(), 1);
  const rayonMax = Math.min(largeur, hauteur) / 2 - 46;
  const cx = largeur / 2, cy = hauteur / 2;
  const pos = new Map();

  [...parSaut.entries()].sort((a, b) => a[0] - b[0]).forEach(([saut, noeuds]) => {
    const rayon = saut === 0 ? 0 : (saut / sautMax) * rayonMax;
    noeuds.sort((a, b) => b.valeur - a.valeur);
    noeuds.forEach((n, i) => {
      const angle = (i / noeuds.length) * Math.PI * 2 - Math.PI / 2;
      pos.set(n.adresse, {
        x: cx + Math.cos(angle) * rayon,
        y: cy + Math.sin(angle) * rayon,
        r: 3 + Math.min(9, Math.log10(1 + n.valeur / SAT) * 3.2),
        n,
      });
    });
  });
  return { pos, sautMax, rayonMax, cx, cy };
}

let etat2D = null;

function dessiner2D(toile) {
  const ctx = toile.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const l = toile.clientWidth, h = toile.clientHeight;
  toile.width = l * dpr; toile.height = h * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, l, h);

  const { pos, sautMax, rayonMax, cx, cy } = positions2D(l, h);
  etat2D = { pos, mode: "2d" };

  // Anneaux de repere, un par saut.
  ctx.strokeStyle = "#1e222a"; ctx.lineWidth = 1;
  ctx.font = "10px ui-monospace, Consolas, monospace";
  ctx.fillStyle = "#575e6a";
  for (let s = 1; s <= sautMax; s++) {
    const r = (s / sautMax) * rayonMax;
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.stroke();
    ctx.fillText(`${s} saut${s > 1 ? "s" : ""}`, cx + r + 5, cy - 3);
  }

  // Liens d'abord, pour qu'ils passent sous les points.
  ctx.strokeStyle = "rgba(120,132,150,.24)"; ctx.lineWidth = 1;
  donneesGraphe.aretes.forEach((a) => {
    const d = pos.get(a.de), v = pos.get(a.vers);
    if (!d || !v) return;
    ctx.beginPath(); ctx.moveTo(d.x, d.y); ctx.lineTo(v.x, v.y); ctx.stroke();
  });

  // Points, les plus contamines en dernier pour qu'ils restent visibles.
  [...pos.values()]
    .sort((a, b) => a.n.valeur - b.n.valeur)
    .forEach(({ x, y, r, n }) => {
      ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = COULEURS[categorie(n)];
      ctx.fill();
      if (n.sanctionnee) {
        ctx.strokeStyle = "rgba(255,59,48,.35)"; ctx.lineWidth = 3; ctx.stroke();
      }
    });
}

async function dessiner3D() {
  const legende = $("#legende-graphe");
  if (!moduleTrois) {
    legende.textContent = "chargement du moteur 3D…";
    try {
      moduleTrois = await import("/graphe3d.js");
    } catch {
      legende.textContent = "moteur 3D indisponible — retour au plan radial";
      basculer("2d");
      return;
    }
  }
  // Toile neuve obligatoire : celle du plan radial porte un contexte « 2d »
  // que WebGL ne peut pas remplacer.
  const toile = toileNeuve();
  try {
    moduleTrois.demarrer(toile, donneesGraphe, { COULEURS, categorie, SAT });
  } catch (erreur) {
    legende.textContent = "WebGL indisponible sur ce poste — retour au plan radial";
    basculer("2d");
    return;
  }
  legende.textContent =
    `${donneesGraphe.noeuds.length} adresses · profondeur = distance à une `
    + `adresse sanctionnée · glissez pour tourner, molette pour zoomer`;
}

function basculer(nouveau) {
  if (mode === nouveau) return;
  mode = nouveau;
  $("#mode-2d").classList.toggle("actif", mode === "2d");
  $("#mode-3d").classList.toggle("actif", mode === "3d");
  if (mode === "2d") { moduleTrois?.arreter?.(); etat2D = null; }
  chargeurs.graphe();
}
$("#mode-2d").addEventListener("click", () => basculer("2d"));
$("#mode-3d").addEventListener("click", () => basculer("3d"));

/* --- Infobulle du plan 2D -------------------------------------------------
   Rebranchée à chaque toile neuve : remplacer l'élément emporte ses
   écouteurs avec lui. */
function brancherInfobulle(toile) {
  toile.addEventListener("mousemove", (e) => {
    if (mode !== "2d" || !etat2D) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    let trouve = null;
    for (const p of etat2D.pos.values()) {
      if ((p.x - x) ** 2 + (p.y - y) ** 2 <= (p.r + 4) ** 2) { trouve = p; break; }
    }
    const bulle = $("#infobulle");
    if (!trouve) { bulle.hidden = true; return; }
    const n = trouve.n;
    bulle.innerHTML = `
      <div class="a">${echapper(n.adresse)}</div>
      <div class="l">${(n.part * 100).toFixed(2)} % contaminé ·
        ${btc(n.valeur)} BTC · saut ${n.saut}</div>
      ${n.detenteur ? `<div class="l">${echapper(n.detenteur)}</div>` : ""}`;
    bulle.hidden = false;
    bulle.style.left = `${Math.min(x + 14, rect.width - 290)}px`;
    bulle.style.top = `${Math.max(y - 10, 6)}px`;
  });
  toile.addEventListener("mouseleave", () => { $("#infobulle").hidden = true; });
}
brancherInfobulle($("#toile"));

let minuterieRedim;
addEventListener("resize", () => {
  clearTimeout(minuterieRedim);
  minuterieRedim = setTimeout(() => {
    if (vueCourante === "graphe" && mode === "2d" && donneesGraphe) {
      dessiner2D(toileNeuve());
    }
  }, 160);
});

/* ==========================================================================
   VUE 4 — MÉTRIQUES
   ========================================================================== */
function courbe(svg, points, cle, couleur, unite) {
  const valeurs = points.map((p) => Number(p[cle] || 0));
  if (!valeurs.length) {
    svg.innerHTML = `<text x="400" y="80" fill="#575e6a" font-size="13"
      text-anchor="middle">aucune mesure sur la période</text>`;
    return;
  }
  const max = Math.max(...valeurs, 1);
  const pas = valeurs.length > 1 ? 800 / (valeurs.length - 1) : 0;
  const y = (v) => 150 - (v / max) * 138;
  const trace = valeurs.map((v, i) => `${i ? "L" : "M"}${(i * pas).toFixed(1)},${y(v).toFixed(1)}`).join("");

  svg.innerHTML = `
    <line x1="0" y1="150" x2="800" y2="150" stroke="#1e222a"/>
    <line x1="0" y1="12"  x2="800" y2="12"  stroke="#1e222a" stroke-dasharray="3 4"/>
    <path d="${trace}L800,150L0,150Z" fill="${couleur}" opacity=".08"/>
    <path d="${trace}" fill="none" stroke="${couleur}" stroke-width="1.6"
          stroke-linejoin="round" stroke-linecap="round"/>
    <text x="4" y="9" fill="#575e6a" font-size="10"
          font-family="ui-monospace,Consolas,monospace">${max.toFixed(max < 10 ? 2 : 0)} ${unite}</text>`;
}

chargeurs.metriques = async () => {
  const cartes = $("#cartes-metriques");
  try {
    const [etat, m] = await Promise.all([api("/api/etat"), api("/api/metriques")]);
    const dernier = m.serie[m.serie.length - 1] || {};

    cartes.innerHTML = [
      ["Débit instantané", dernier.debit_instantane_tx_s ?? 0, "tx/s"],
      ["Latence médiane", dernier.latence_mediane_recente_ms ?? 0, "ms"],
      ["Latence p95 (60 s)", dernier.latence_p95_recente_ms ?? 0, "ms"],
      ["Transactions criblées", nombre(dernier.transactions_traitees ?? 0), ""],
      ["Adresses surveillées", nombre(etat.btc_surveillees), "BTC"],
      ["Adresses contaminées", nombre(etat.contaminations), ""],
      ["Messages illisibles", dernier.messages_illisibles ?? 0, ""],
      ["Dossiers ouverts", etat.dossiers_ouverts ?? 0, ""],
    ].map(([t, v, u]) => `
      <div class="carte"><dt>${t}</dt>
      <dd>${v}${u ? `<span class="unite">${u}</span>` : ""}</dd></div>`).join("");

    courbe($("#courbe-debit"), m.serie, "debit_instantane_tx_s", "#2f9e63", "tx/s");
    courbe($("#courbe-latence"), m.serie, "latence_p95_recente_ms", "#ff8f0a", "ms");
  } catch (erreur) {
    cartes.innerHTML = `<div class="erreur">${echapper(erreur.message)}</div>`;
  }
};

/* ========================================================================== */
rafraichirEtat();
setInterval(rafraichirEtat, 10000);
connecterFlux();
