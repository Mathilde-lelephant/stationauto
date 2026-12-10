# Stationnement auto — paiement hebdo du stationnement résident (PayByPhone)

L'utilisateur saisit **son identifiant PayByPhone, son mot de passe et sa plaque**. Le service détecte seul le véhicule, la zone et le tarif résident, ainsi que la carte bancaire. Chaque dimanche à 9h, une notification push demande « Payer la semaine ? », avec les boutons **✅ Payer** et **⏸ Non, pause**.

| | Mode **automatique** | Mode **sécurité maximale** |
|---|---|---|
| Sans réponse | Paiement lundi à 7h | Rien n'est payé, alerte URGENT lundi à 7h |
| « Payer » | Paiement immédiat | Paiement immédiat |
| Où est la clé qui déverrouille l'accès PayByPhone | KMS (serveur) | KMS **et** l'appareil de l'utilisateur |
| Si toute l'infrastructure fuite | L'attaquant pourrait payer des tickets | L'attaquant ne peut rien payer |
| Appareils | Plusieurs | Seulement celui de l'inscription |

Un paiement du dimanche vaut pour le lundi à Paris. Une semaine est considérée comme couverte si un ticket court jusqu'au samedi 20h au moins.

---

## Architecture

```
 Navigateur / PWA ──HTTPS──► SITE (public)                 WORKER (privé, sans port public)
   · formulaire                 · /api/connect               · boucle toutes les 5 min
   · service worker             · tableau de bord            · /internal/pay-now
   · clé d'appareil             · peut CHIFFRER (KMS)        · seul à pouvoir DÉCHIFFRER (KMS)
     (IndexedDB, mode max)      · ne peut PAS déchiffrer     · appelle PayByPhone, envoie les push
                                        │                               │
                                        └──────────► PostgreSQL ◄───────┘
                                          jetons chiffrés uniquement
```

### Ce qui est stocké

| Donnée | Stockage |
|---|---|
| Mot de passe PayByPhone | **Jamais.** Il sert à une seule requête vers PayByPhone, puis il est effacé de la mémoire |
| Identifiant PayByPhone | Jamais en clair : seulement une empreinte HMAC, pour retrouver le compte |
| Jeton de reconnexion (refresh token) | Chiffré en AES-256-GCM avec une clé propre à l'utilisateur, elle-même chiffrée par le KMS. Il est lié à l'utilisateur et change à chaque usage |
| Mode max : couche supplémentaire | Chiffrée avec une clé de 256 bits qui n'existe que dans le navigateur de l'utilisateur |
| Plaque, zone, tarif, carte | En clair (carte limitée au type et aux 4 derniers chiffres) |

### Protections en place

- **Séparation des rôles :** le site ne peut que chiffrer, seul le worker peut déchiffrer.
- **Rotation du jeton** à chaque usage, plus une rotation quotidienne en mode auto pour éviter son expiration.
- **Pas de double paiement :** la semaine est verrouillée (`paying`) avant tout paiement. Après un échec, aucune nouvelle tentative automatique, mais une alerte URGENT.
- **Liens des notifications** signés, limités à une semaine et un utilisateur, et valables 3 jours. Le lien « pause » passe dans le fragment `#…`, qui n'apparaît jamais dans les logs.
- **Protection CSRF :** API en JSON uniquement, avec cookie `SameSite=Lax`. En-têtes CSP stricte, HSTS et `X-Frame-Options: DENY`.
- **Limite de tentatives :** 8 connexions par IP toutes les 15 minutes.
- **Erreurs de validation** reformulées, pour que la réponse ne recopie jamais le mot de passe.
- **Journal d'audit** de chaque déchiffrement, paiement, connexion et suppression, sans aucun secret.
- **Suppression du compte** en un clic : jetons, appareils et historique sont effacés.

---

## Démarrer en local

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python -m app.tools gen-master-key   # → LOCAL_MASTER_KEY
python -m app.tools gen-vapid        # → VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY
python -m app.tools gen-secret       # → APP_SECRET, puis INTERNAL_TOKEN
# Dans .env : DATABASE_URL=sqlite:///./stationauto.db, WORKER_URL=http://localhost:8001

set -a; . ./.env; set +a
uvicorn app.web:app --port 8000 &
uvicorn app.worker:app --port 8001 &
pytest -q                             # 24 tests
```

Les notifications push exigent HTTPS, sauf sur `localhost`. Sur iPhone, il faut iOS 16.4 ou plus récent, et ajouter le site à l'écran d'accueil.

## Déployer

### Gratuitement (Render + Neon + GitHub Actions)

Suis **[DEPLOIEMENT-GRATUIT.md](DEPLOIEMENT-GRATUIT.md)**. Tout se fait dans le navigateur, sans KMS : le site chiffre avec la clé publique du worker (`KEY_PROVIDER=sealedbox`), et seul GitHub Actions détient la clé privée.

### Sur un serveur (docker compose)

```bash
cp .env.example .env   # remplir toutes les valeurs, KEY_PROVIDER=aws en production
docker compose up -d --build
```

Mets le site derrière un reverse proxy HTTPS (Caddy, Traefik, ou le load balancer de ton hébergeur).

### Séparation des rôles en production (AWS KMS)

1. Crée une clé KMS symétrique, par exemple dans `eu-west-3` (Paris).
2. **Rôle du site :** autorise seulement `kms:Encrypt` sur cette clé.
3. **Rôle du worker :** autorise `kms:Decrypt`, avec la condition `kms:EncryptionContextKeys = user`.
4. Lance le site et le worker avec des identités différentes : rôles IAM, comptes de service ou machines distinctes. Avec un seul `docker compose` qui partage la même clé, la séparation n'est que logique.
5. Active CloudTrail sur la clé, pour garder une trace de chaque déchiffrement côté AWS.

Pour un autre KMS (Scaleway Key Manager, HashiCorp Vault Transit…), implémente `KeyProvider.wrap/unwrap` dans `app/crypto.py`. Ça fait une vingtaine de lignes.

---

## ⚠️ À vérifier avec un vrai compte PayByPhone avant d'ouvrir le service

Le code n'a pas pu être testé contre PayByPhone : l'environnement de développement n'y avait pas accès. Tous les appels PayByPhone ont été simulés dans les tests. Points à valider :

1. **Refresh token :** l'échange `grant_type=password` renvoie-t-il bien un `refresh_token` ? Le code refuse l'inscription sinon. L'échange `grant_type=refresh_token` fonctionne-t-il avec `client_id=paybyphone_web`, et combien de temps le jeton reste-t-il valable ?
   - **Mode max :** le serveur ne peut pas faire tourner le jeton entre deux confirmations. Si celui-ci expire en moins de 7 jours, le mode max demandera une reconnexion chaque semaine.
2. **Détection du tarif :** le tarif résident est repéré par la présence de « sident » dans son nom (`getRateOptionsV1`). Vérifie le libellé exact.
3. **Durée :** `RESIDENT_DURATION=7` / `RESIDENT_UNIT=Days`. Vérifie avec `acceptedTimeUnits` que c'est bien le produit hebdomadaire à 9 €.
4. **Paiement du dimanche :** vérifie dans l'app que le ticket acheté le dimanche couvre bien la semaine jusqu'au samedi 20h.
5. **Validation bancaire (3-D Secure) :** non gérée. Le paiement échoue, et l'utilisateur reçoit l'alerte URGENT.

## Limites connues

- **API non officielle :** PayByPhone peut la modifier ou bloquer le service. Son utilisation commerciale est probablement contraire à ses CGU. Fais-le vérifier par un juriste avant tout lancement payant.
- **Limiteur en mémoire :** il ne fonctionne que sur une instance du site. Avec plusieurs instances, passe par Redis ou le pare-feu.
- **Worker unique :** un seul worker à la fois (`replicas: 1`).
- **Notifications push uniquement :** pas encore d'e-mail en secours si l'utilisateur coupe les notifications.
- **RGPD :** une analyse d'impact (AIPD) est très probablement nécessaire, puisque tu détiens de quoi déclencher des paiements. Il te faudra aussi une politique de confidentialité, des CGU et une procédure de notification de violation.

## Crédits

Les requêtes GraphQL PayByPhone viennent de [paybybot3](https://github.com/rklf/paybybot3) (MIT, © 2019 Louis Abraham). La licence MIT impose de conserver cette mention.
