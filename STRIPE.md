# Activer l'abonnement payant (Stripe)

Tarif : 4 € par mois et par voiture, premier mois offert une seule fois. Compte environ 45 minutes, hors délai de validation de ton compte Stripe.

**Commence en mode test**, puis refais les étapes 2 à 6 en mode production quand tout fonctionne.

## 1. Créer le compte Stripe
1. Crée ton compte sur **stripe.com**. Choisis le type d'entreprise **Entreprise individuelle**, puis renseigne ton SIREN et l'IBAN de ton compte pro Indy.
2. Ouvre la page des détails publics. Le menu change selon les versions du Dashboard, donc passe par l'adresse directe : **https://dashboard.stripe.com/test/settings/public** en mode test, ou **https://dashboard.stripe.com/settings/public** en production. Sinon, cherche « public details » dans la barre de recherche du Dashboard. Renseigne :
   - nom affiché : `Stationnement auto` ;
   - e-mail du support ;
   - **URL des conditions d'utilisation** : `https://<ton-site>.onrender.com/cgu`. Sans cette URL, la case « J'accepte les conditions générales » du paiement ne fonctionne pas.
   - **URL de la politique de confidentialité** : `…/confidentialite`.

## 2. Créer le prix
1. Va dans **Catalogue de produits → Ajouter un produit**.
2. Nom : `Abonnement Stationnement auto`.
3. Prix : **4,00 EUR**, **récurrent**, **mensuel**, modèle **Tarif standard** (par unité).
4. Copie l'identifiant du prix (`price_…`). C'est `STRIPE_PRICE_ID`.

L'essai de 30 jours (premier mois offert) est géré par le code, pas par le produit.

## 3. Factures et e-mails
1. Dans **Paramètres → Facturation → Factures**, ajoute en pied de facture : ton nom, ton SIREN et `TVA non applicable, art. 293 B du CGI`.
2. Dans **Paramètres → E-mails clients**, active les reçus de paiement, l'e-mail de fin de période d'essai et l'e-mail d'échec de paiement.

## 4. Portail client
Dans **Paramètres → Facturation → Portail client**, active :
- la mise à jour du moyen de paiement ;
- l'historique des factures ;
- la **résiliation**, en mode **à la fin de la période de facturation** ;
- les liens vers les CGU et la politique de confidentialité.

## 5. Webhook
1. Va dans **Développeurs → Webhooks → Ajouter un endpoint**.
2. URL : `https://<ton-site>.onrender.com/stripe/webhook`.
3. Événements :
   - `checkout.session.completed`
   - `customer.subscription.created`
   - `customer.subscription.updated`
   - `customer.subscription.deleted`
   - `customer.subscription.trial_will_end`
   - `invoice.payment_failed`
4. Copie le **secret de signature** (`whsec_…`). C'est `STRIPE_WEBHOOK_SECRET`.

## 6. Clé d'API
Dans **Développeurs → Clés API → Créer une clé restreinte**, avec ces droits :
- *Checkout Sessions* : écriture ;
- *Customer portal* : écriture ;
- *Subscriptions* : écriture ;
- *Customers* : lecture.

C'est `STRIPE_SECRET_KEY` (`rk_…`). Une clé restreinte limite les dégâts si elle fuite.

## 7. Brancher le site et le worker
- **Render → Environment :** `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_ID`, `BILLING_ENABLED=true`, et les champs de l'éditrice : `OPERATOR_*`, `MEDIATOR`, `OPERATOR_SIREN`, `OPERATOR_RCS`.
- **GitHub → Settings → Secrets and variables → Actions → Variables :** `BILLING_ENABLED` = `true` et `PRICE_LABEL` = `4 € par mois et par voiture`.

⚠️ **Sans `BILLING_ENABLED=true` côté GitHub, le worker servirait tout le monde gratuitement.**

## 8. Tester (mode test)
1. Dans ton espace, clique sur **Commencer le mois offert**, puis paie avec la carte `4242 4242 4242 4242` (date future, n'importe quel code).
2. L'espace doit afficher « Mois offert ».
3. Dans Stripe, l'onglet **Webhooks** doit montrer les événements livrés (code 200).
4. Clique sur **Gérer l'abonnement**, résilie, et vérifie l'état dans l'espace.
5. Pour simuler un refus de paiement, recommence avec la carte `4000 0000 0000 0341`.

## Bon à savoir
- **Render gratuit s'endort.** Stripe réessaie automatiquement un webhook qui échoue pendant le réveil, donc aucun événement n'est perdu. En revanche, tes clients attendront environ une minute à la première visite. Pour un service payant, l'offre Render *Starter* (7 $ par mois) supprime la mise en veille.
- **Rétractation :** si un client se rétracte dans les 14 jours, rembourse-le au prorata depuis Stripe (**Paiements → Rembourser**) sous 14 jours. Rien n'est automatique.
