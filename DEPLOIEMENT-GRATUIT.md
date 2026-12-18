# Mettre en ligne gratuitement : Render + Neon + GitHub Actions

Tout se fait depuis le navigateur, sans rien installer. Compte environ 30 minutes.

| Rôle | Service | Coût |
|---|---|---|
| Site public (inscription, tableau de bord) | Render, web service *Free* | 0 € |
| Base de données | Neon, plan *Free* | 0 € |
| Worker (questions, paiements, notifications) | GitHub Actions | 0 € (dépôt privé : environ 300 min/mois sur les 2 000 offertes) |

**Sécurité :** Render ne reçoit que la **clé publique** du worker, donc il ne peut pas déchiffrer les jetons. La clé privée ne vit que dans les secrets GitHub.

---

## 1. Générer les clés

1. Ouvre `tools/generer-cles.html` avec Chrome, Edge ou Firefox, d'un simple double-clic.
2. Clique sur **Générer**. Garde l'onglet ouvert jusqu'à la fin de l'étape 5.

## 2. Base de données (Neon)

1. Crée un compte sur **neon.com**, sans carte bancaire.
2. Crée un projet dans la région **AWS Europe Central (Frankfurt)**.
3. Clique sur **Connect**, **désactive** « Connection pooling », puis copie la chaîne de connexion.
   - Elle ressemble à `postgresql://…@ep-xxx.eu-central-1.aws.neon.tech/neondb?sslmode=require`.
   - C'est ta valeur `DATABASE_URL`. Les tables sont créées automatiquement au premier lancement.

## 3. Dépôt GitHub (privé)

1. Crée un dépôt **privé** `stationauto` et envoie-y tout le dossier du projet, `.github/` compris.
   - Pour le dossier `.github/workflows/worker.yml`, passe par **Add file → Create new file**, comme pour ton bot perso.
2. Va dans **Settings → Secrets and variables → Actions → New repository secret** et crée :

| Secret | Valeur |
|---|---|
| `DATABASE_URL` | chaîne Neon (étape 2) |
| `APP_SECRET` | page de clés |
| `WORKER_PUBLIC_KEY` | page de clés |
| `WORKER_PRIVATE_KEY` | page de clés (**uniquement ici**) |
| `VAPID_PUBLIC_KEY` | page de clés |
| `VAPID_PRIVATE_KEY` | page de clés |
| `VAPID_SUBJECT` | `mailto:ton-adresse@exemple.fr` |
| `PUBLIC_URL` | l'adresse Render (étape 5) ; mets n'importe quoi en attendant, puis corrige |

## 4. Token pour que le site réveille le worker

1. Va sur **github.com/settings/personal-access-tokens/new**.
2. Dans **Repository access**, choisis **Only select repositories**, puis `stationauto`.
3. Dans **Permissions → Repository → Actions**, choisis **Read and write**. Rien d'autre.
4. Clique sur **Generate** et copie le token. C'est `GITHUB_DISPATCH_TOKEN`.

## 5. Site (Render)

1. Crée un compte sur **render.com**.
2. Clique sur **New → Blueprint**, puis choisis ton dépôt `stationauto`. Render lit `render.yaml`.
3. Remplis les variables demandées :

| Variable | Valeur |
|---|---|
| `DATABASE_URL` | chaîne Neon |
| `APP_SECRET` | page de clés, **la même** que sur GitHub |
| `PUBLIC_URL` | `https://stationauto.onrender.com`, l'adresse affichée par Render |
| `WORKER_PUBLIC_KEY` | page de clés (**pas** la privée) |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | page de clés |
| `VAPID_SUBJECT` | `mailto:ton-adresse@exemple.fr` |
| `GITHUB_DISPATCH_REPO` | `ton-pseudo/stationauto` |
| `GITHUB_DISPATCH_TOKEN` | token de l'étape 4 |
| `CRON_TOKEN` | une longue suite de lettres et chiffres au hasard (voir étape 7) |

4. Remplis aussi `OPERATOR_NAME`, `OPERATOR_ADDRESS` et `OPERATOR_EMAIL`, et si besoin `OPERATOR_STATUS` et `OPERATOR_SIREN`. Ils apparaissent dans les mentions légales, les CGU et la politique de confidentialité ; tant qu'ils sont vides, ces pages affichent « à compléter ».
5. Clique sur **Apply**. Après 2 à 3 minutes de construction, le site est en ligne.
6. Retourne sur GitHub et corrige le secret `PUBLIC_URL` avec l'adresse Render.
7. Ferme la page de génération de clés.

## 6. Tester

1. Ouvre l'adresse Render sur ton téléphone. Sur iPhone, ajoute-la d'abord à l'écran d'accueil (**Partager → Sur l'écran d'accueil**), puis ouvre-la depuis l'icône.
2. Inscris-toi, puis clique sur **Tester une notification** dans le tableau de bord.
3. Sur GitHub, va dans **Actions → Worker stationnement → Run workflow**. Le run doit afficher « tick terminé ».
4. Pour voir la question arriver, attends dimanche 9h, ou lance « Run workflow » un dimanche après 9h.

## 7. Second déclencheur (cron-job.org)

GitHub ne garantit pas ses horaires : il peut retarder ou sauter une exécution planifiée (c'est arrivé un lundi matin). Un service externe gratuit appelle donc le site, et le site lance le worker quand il y a quelque chose à faire.

1. Crée un compte gratuit sur https://cron-job.org (fuseau **Europe/Paris** dans les réglages du compte).
2. Crée 3 tâches avec la même adresse `https://ton-site.onrender.com/internal/cron?cle=TA_CRON_TOKEN`, **Execution schedule → Custom** :
   - **Dimanche** : jour *Sunday*, heures *9 à 20*, minutes *0, 10, 20, 30, 40, 50*.
   - **Lundi** : jour *Monday*, heures *7 à 17*, minutes *0, 10, 20, 30, 40, 50*. C'est le paiement : il faut des appels toute la journée pour rattraper un raté.
   - **Nuit** : tous les jours, heure *4*, minute *5*.
3. Dans l'onglet **Advanced** de chaque tâche : décoche **Save responses in job history**, et mets **Timeout** au maximum.
4. Le site répond **204** (réponse vide) quand tout va bien, avec l'état dans l'en-tête `X-Cron` ; **404** veut dire que la clé ne correspond pas à `CRON_TOKEN` sur Render. Le premier appel d'une série peut échouer le temps que Render se réveille : c'est normal.
5. cron-job.org désactive une tâche après trop d'échecs et t'envoie un e-mail : réactive-la aussitôt.

Les deux déclencheurs peuvent tourner ensemble : le worker vérifie l'heure et l'état de chaque semaine, il ne paie jamais deux fois.

## 8. Alertes pour toi (ntfy)

Tu es prévenue sur ton téléphone si le worker ne tourne pas, plante, ou si le paiement d'un compte échoue. Les alertes ne contiennent aucune donnée personnelle, seulement des numéros de compte internes.

1. Installe l'app **ntfy** (Android ou iPhone).
2. Choisis un nom de sujet long et impossible à deviner (par exemple `stationauto-` suivi de 20 lettres au hasard) et abonne-toi à ce sujet dans l'app. Quiconque connaît ce nom peut lire les alertes : garde-le secret.
3. Mets ce nom dans `ALERT_NTFY_TOPIC` sur Render, **et** dans GitHub : **Settings → Secrets and variables → Actions → Variables → New repository variable**, nom `ALERT_NTFY_TOPIC`.

## 9. Bêta gratuite

Pour offrir le service à des testeurs pendant que l'abonnement est actif pour les autres, mets leurs identifiants PayByPhone (numéro ou e-mail) dans `FREE_ACCOUNTS` sur Render, séparés par des virgules (`0612345678, amie@exemple.fr`). Le testeur doit se connecter (ou se reconnecter) **après** l'ajout. Son espace affiche « Accès bêta offert ».

## 10. Espace d'administration

Mets un mot de passe long (au moins 20 caractères, idéalement généré par ton gestionnaire de mots de passe) dans `ADMIN_PASSWORD` sur Render, puis ouvre `https://ton-site.onrender.com/admin`.

Tu y vois les comptes, leur abonnement, la semaine en cours, le dernier passage du worker et le journal des événements. Sur la fiche d'un compte, tu peux le mettre en pause ou le réactiver, offrir ou retirer l'accès bêta (effet immédiat), résilier l'abonnement Stripe, envoyer une notification test ou supprimer le compte.

La session admin dure 8 heures. 5 essais de mot de passe ratés bloquent la connexion 15 minutes. Chaque connexion et chaque action est inscrite dans le journal. Sans `ADMIN_PASSWORD`, l'adresse `/admin` n'existe pas.

---

## Ce qu'il faut savoir

- **Render s'endort** après 15 min sans visite. La première page met environ une minute à s'afficher, ensuite c'est instantané. Avec cron-job.org (étape 7), le site est réveillé toutes les 10 minutes.
- **Bouton « Payer » :** le site réveille le workflow GitHub, qui démarre en 10 à 60 secondes. La notification dit « Paiement lancé », puis la confirmation ✅ arrive.
- **Retards de GitHub :** les tâches planifiées peuvent prendre quelques minutes de retard. Le paiement du lundi part donc entre 7h00 et environ 7h30, bien avant le début du stationnement payant à 9h.
- **Usage commercial :** pour ouvrir le service à d'autres personnes, relis les conditions des offres gratuites, ainsi que celles de PayByPhone (voir le README).
