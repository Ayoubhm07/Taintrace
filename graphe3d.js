/* ==========================================================================
   GRAPHE 3D — chargé à la demande, jamais au premier rendu.

   POURQUOI CE MODULE EST SÉPARÉ
   ------------------------------
   Three.js pèse 675 Ko. Le charger sur la page d'accueil ferait payer ce poids
   à tous les visiteurs, y compris ceux qui ne regarderont jamais le graphe —
   et ferait tomber le score de performance. Il est donc importé par
   `import()` dynamique, uniquement quand on clique sur « Volume 3D ».

   CE QUE LA 3D APPORTE, ET SA LIMITE
   -----------------------------------
   La profondeur (axe Z) porte la distance à une adresse sanctionnée. On voit
   donc d'un coup d'œil combien de mains l'argent a traversées, et à quel point
   chaque couche se densifie — ce qu'un plan 2D ne montre qu'en aplatissant.

   Sa limite est réelle : au-delà de quelques centaines de points, l'occlusion
   (les points se cachent entre eux) rend la lecture plus difficile qu'en 2D.
   C'est pourquoi le plan radial reste la vue par défaut et que l'API borne
   l'échantillon à 200 nœuds.
   ========================================================================== */

import * as THREE from "/vendor/three.module.min.js";

let scene, camera, rendu, groupe, animation, toileCourante;
let rotationX = -0.32, rotationY = 0.52;
let cible = { x: rotationX, y: rotationY };
let ecouteurs = [];

const PROFONDEUR_PAR_SAUT = 110;   // écartement des couches, en unités de scène
const RAYON_COUCHE = 190;

function hexVersCouleur(hex) {
  return new THREE.Color(hex);
}

/** Place les nœuds : anneau par couche, profondeur = nombre de sauts. */
function positionner(noeuds) {
  const parSaut = new Map();
  noeuds.forEach((n) => {
    const s = n.saut ?? 0;
    if (!parSaut.has(s)) parSaut.set(s, []);
    parSaut.get(s).push(n);
  });

  const positions = new Map();
  const sautMax = Math.max(...parSaut.keys(), 1);

  [...parSaut.entries()].sort((a, b) => a[0] - b[0]).forEach(([saut, groupe]) => {
    // Décalage en Z : la première couche au fond, la dernière devant.
    const z = (saut - sautMax / 2) * PROFONDEUR_PAR_SAUT;
    groupe.sort((a, b) => b.valeur - a.valeur);
    groupe.forEach((n, i) => {
      // Spirale de Fermat : répartit les points sans agglomérat au centre,
      // contrairement à une répartition angulaire régulière.
      const t = (i + 0.5) / groupe.length;
      const angle = i * 2.399963;                    // angle d'or, en radians
      const rayon = saut === 0 ? 0 : Math.sqrt(t) * RAYON_COUCHE;
      positions.set(n.adresse, {
        x: Math.cos(angle) * rayon,
        y: Math.sin(angle) * rayon,
        z,
        n,
      });
    });
  });
  return positions;
}

export function demarrer(toile, donnees, aides) {
  arreter();
  toileCourante = toile;

  const largeur = toile.clientWidth;
  const hauteur = toile.clientHeight;

  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(52, largeur / hauteur, 1, 4000);
  camera.position.set(0, 0, 700);

  rendu = new THREE.WebGLRenderer({ canvas: toile, antialias: true, alpha: true });
  rendu.setPixelRatio(Math.min(devicePixelRatio, 2));   // au-delà de 2, le coût
  rendu.setSize(largeur, hauteur, false);               // dépasse le gain visible
  rendu.setClearColor(0x000000, 0);

  groupe = new THREE.Group();
  scene.add(groupe);

  const positions = positionner(donnees.noeuds);

  /* --- Liens ------------------------------------------------------------
     Un seul objet LineSegments pour toutes les arêtes : un objet par lien
     ferait des milliers d'appels de dessin par image. */
  const sommetsLiens = [];
  donnees.aretes.forEach((a) => {
    const d = positions.get(a.de), v = positions.get(a.vers);
    if (!d || !v) return;
    sommetsLiens.push(d.x, d.y, d.z, v.x, v.y, v.z);
  });
  if (sommetsLiens.length) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position",
      new THREE.Float32BufferAttribute(sommetsLiens, 3));
    groupe.add(new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
      color: 0x7884
      , transparent: true, opacity: 0.18,
    })));
  }

  /* --- Points -----------------------------------------------------------
     Un nuage de points avec couleur par sommet : un seul appel de dessin
     pour les 200 nœuds, quelle que soit leur variété. */
  const coords = [], couleurs = [], tailles = [];
  positions.forEach(({ x, y, z, n }) => {
    coords.push(x, y, z);
    const c = hexVersCouleur(aides.COULEURS[aides.categorie(n)]);
    couleurs.push(c.r, c.g, c.b);
    tailles.push(6 + Math.min(22, Math.log10(1 + n.valeur / aides.SAT) * 7));
  });

  const geoPoints = new THREE.BufferGeometry();
  geoPoints.setAttribute("position", new THREE.Float32BufferAttribute(coords, 3));
  geoPoints.setAttribute("color", new THREE.Float32BufferAttribute(couleurs, 3));
  geoPoints.setAttribute("taille", new THREE.Float32BufferAttribute(tailles, 1));

  // Nuanceur minimal : la taille d'un point décroît avec la distance, sinon
  // les couches du fond paraissent aussi grosses que celles de devant.
  const materiau = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    vertexShader: `
      attribute float taille;
      varying vec3 vCouleur;
      void main(){
        vCouleur = color;
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_PointSize = taille * (320.0 / -mv.z);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vCouleur;
      void main(){
        vec2 d = gl_PointCoord - vec2(0.5);
        float r = length(d);
        if (r > 0.5) discard;                       // disque, pas carré
        float bord = smoothstep(0.5, 0.36, r);
        gl_FragColor = vec4(vCouleur, bord);
      }`,
    vertexColors: true,
  });
  groupe.add(new THREE.Points(geoPoints, materiau));

  /* --- Rotation à la souris --------------------------------------------- */
  let glisse = false, dernierX = 0, dernierY = 0;

  const surAppui = (e) => {
    glisse = true;
    dernierX = e.clientX ?? e.touches?.[0]?.clientX ?? 0;
    dernierY = e.clientY ?? e.touches?.[0]?.clientY ?? 0;
  };
  const surDeplacement = (e) => {
    if (!glisse) return;
    const x = e.clientX ?? e.touches?.[0]?.clientX ?? 0;
    const y = e.clientY ?? e.touches?.[0]?.clientY ?? 0;
    cible.y += (x - dernierX) * 0.006;
    cible.x += (y - dernierY) * 0.006;
    cible.x = Math.max(-1.3, Math.min(1.3, cible.x));
    dernierX = x; dernierY = y;
  };
  const surRelache = () => { glisse = false; };
  const surMolette = (e) => {
    e.preventDefault();
    camera.position.z = Math.max(260, Math.min(1600,
      camera.position.z + e.deltaY * 0.6));
  };

  const brancher = (cible_, evenement, fn, options) => {
    cible_.addEventListener(evenement, fn, options);
    ecouteurs.push([cible_, evenement, fn]);
  };
  brancher(toile, "pointerdown", surAppui);
  brancher(window, "pointermove", surDeplacement);
  brancher(window, "pointerup", surRelache);
  brancher(toile, "wheel", surMolette, { passive: false });

  /* --- Boucle de rendu ---------------------------------------------------
     Interpolation vers la cible : la rotation glisse au lieu de sauter, sans
     coûter davantage — c'est une multiplication par image. */
  const boucle = () => {
    animation = requestAnimationFrame(boucle);
    rotationX += (cible.x - rotationX) * 0.08;
    rotationY += (cible.y - rotationY) * 0.08;
    if (!glisse) cible.y += 0.0012;              // dérive lente, lisible
    groupe.rotation.x = rotationX;
    groupe.rotation.y = rotationY;
    rendu.render(scene, camera);
  };
  boucle();
}

export function arreter() {
  if (animation) cancelAnimationFrame(animation);
  animation = null;

  ecouteurs.forEach(([c, e, fn]) => c.removeEventListener(e, fn));
  ecouteurs = [];

  // Liberation explicite de la memoire graphique : sans cela, basculer dix
  // fois entre 2D et 3D finit par saturer la carte.
  if (groupe) {
    groupe.traverse((objet) => {
      objet.geometry?.dispose?.();
      objet.material?.dispose?.();
    });
  }
  rendu?.dispose?.();
  scene = camera = rendu = groupe = null;
  toileCourante = null;

  // Le remplacement de la toile n'est PAS fait ici : `app.js` en est
  // proprietaire et fournit une toile neuve a chaque changement de mode.
  // Une toile ne peut porter qu'un seul type de contexte pendant sa vie ;
  // centraliser evite que les deux modes se marchent dessus.
}
