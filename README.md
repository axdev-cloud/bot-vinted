# bot-vinted

Bot qui surveille Vinted et te prévient dès qu'une annonce correspondant à tes
critères (marque, taille, prix, état, couleur, mots-clés…) est publiée.

## Installation

Il faut Python 3.10 ou plus récent.

```bash
git clone <ce dépôt> && cd bot-vinted
python -m venv .venv && source .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.yaml config.yaml                   # Windows : copy config.example.yaml config.yaml
```

## Configurer ta recherche

Ouvre `config.yaml` et décris la veste recherchée. Deux méthodes, que tu peux combiner :

1. **Copier une URL Vinted (recommandé)** : fais ta recherche sur vinted.fr avec
   tous les filtres voulus (catégorie, marque, taille, couleur, état, prix), puis
   colle l'URL de la page dans `vinted_url`. Le bot reprend exactement ces filtres.
2. **Critères écrits à la main** : `search_text`, `price_min`, `price_max`,
   `brands`, `sizes`, `colors`, `conditions`, `must_include`, `exclude`.

Dans les deux cas, le bot revérifie chaque annonce : le prix, la marque, la
taille, l'état et les mots exclus. Il ignore les majuscules et les accents.

## Lancer le bot

```bash
python vinted_bot.py                 # surveille en continu (Ctrl+C pour arrêter)
python vinted_bot.py --once          # une seule recherche
python vinted_bot.py --show-existing # affiche aussi les annonces déjà en ligne
python vinted_bot.py -v              # mode détaillé (montre pourquoi une annonce est refusée)
```

Au premier lancement, le bot mémorise les annonces déjà en ligne, puis ne te
signale que les nouvelles. Les annonces déjà vues sont enregistrées dans
`seen_items.json`.

## Notifications

Les nouvelles annonces s'affichent toujours dans le terminal. Tu peux aussi
les recevoir sur ton téléphone :

- **Discord** : crée un webhook (Paramètres du salon › Intégrations › Webhooks)
  et colle son URL dans `notifications.discord.webhook_url`.
- **Telegram** : crée un bot avec @BotFather, puis renseigne `bot_token` et ton
  `chat_id` (tu peux l'obtenir avec @userinfobot). Envoie d'abord un message à
  ton bot pour qu'il ait le droit de t'écrire.

## Bon à savoir

- Le bot utilise l'API publique non officielle du site Vinted, sans compte.
  Si Vinted la modifie, le bot peut cesser de fonctionner.
- Garde un intervalle raisonnable (60 s par défaut) pour ne pas être bloqué.
- Le bot ne fait que chercher et prévenir : il n'achète rien à ta place.

## Tests

```bash
pip install pytest && python -m pytest tests
```
