# Bac à sable Open WebUI (CoursIA) — issue #27, palier (a)

Un conteneur Open WebUI **supplémentaire** sur ai-01 (`sandbox-open-webui`), à côté des sept
tenants de production et **jamais l'un d'eux** : sa propre base (`sandbox_db`), son propre
préfixe Qdrant (`owui-sandbox`), un plafond mémoire dur, et un **LLM simulé déterministe** au
lieu d'un vrai modèle — zéro GPU, zéro API payante. Il donne à une classe une URL stable et des
réponses reproductibles, même quand le moteur est sous contention ou l'embedder en panne.

| Élément    | Valeur                                                                                                                                            |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| Fichiers   | `docker-compose-sandbox.yaml`, `sandbox.env.example`, `scripts/sandbox-reset.py`, cette page                                                      |
| Conteneurs | `sandbox-open-webui` (image `ghcr.io/open-webui/open-webui:v0.14.0`) et `sandbox-mock-llm` (`node:22-alpine` + le `server.mjs` du dépôt de cours) |
| Réseau     | `open-webui-shared` (pour joindre `postgres`) + réseau propre du projet ; le mock n'est que sur le réseau du projet                               |
| Base       | `sandbox_db` sur `open-webui-postgres` (même serveur que les tenants, base distincte)                                                             |
| Vecteurs   | serveur Qdrant partagé, préfixe `owui-sandbox` : les collections s'appellent `owui-sandbox_<id>`                                                  |
| Mémoire    | `mem_limit: 2g` + `memswap_limit: 2g` (plafond dur, pas de swap en plus) ; mock 128 Mo                                                            |
| WebSocket  | gestionnaire en mémoire (pas de Redis : rien de partagé avec les tenants)                                                                         |
| Accès      | LAN d'abord : `http://<ai-01>:8099` ; nom public `sandbox.myia.io` seulement quand `myia-po-2023:IISManagement` l'a provisionné                   |
| Secrets    | seulement dans `sandbox.env` (ignoré par git) — jamais dans un commit, un journal ou un tableau                                                   |

## Ce qui est figé dans le compose (et pourquoi)

Le script de reset **vérifie** que `docker-compose-sandbox.yaml` porte toujours ces valeurs ; en
changer une est une modification du fichier, revue en PR.

- image `v0.14.0` épinglée — parité production (flotte 7/7 à cette version depuis le 16/12/2026), tests étudiants reproductibles ;
- `OPENAI_API_BASE_URL` et `RAG_OPENAI_API_BASE_URL` = `http://mock-llm:11500/v1` — pas de vrai modèle ;
- `DATABASE_URL` … `/sandbox_db` et `QDRANT_COLLECTION_PREFIX: owui-sandbox` — jamais les données d'un tenant ;
- `WEBUI_NAME` distinct et bandeau non masquable (`WEBUI_BANNERS`) — jamais confondu avec un tenant ;
- **variables préfixées `SANDBOX_`** : en Compose, l'environnement du shell passe avant
  `--env-file`, et les shells de cette machine portent des noms `QDRANT_*` — un nom non préfixé
  prendrait silencieusement la valeur du shell au lieu de celle de `sandbox.env`.

## D'où vient le mock

Il n'existe **pas d'image** du mock : la suite du cours (`groupe-owui-qa/docker-compose.yml`)
lance `node:22-alpine` avec `mock-llm/server.mjs` monté en lecture seule — un script sans
dépendance (`node:http`, `node:crypto`) qui sert `/v1/chat/completions` (`mock-echo`) et
`/v1/embeddings` (`mock-embed`, 256 d). Le bac à sable reprend cette forme à l'identique :
même image, même montage `:ro` depuis un checkout du dépôt de cours. Rien n'est copié dans ce
dépôt, rien n'est écrit dans celui du cours.

## Première mise en service (étape 3 — après la porte disque et l'annonce)

Rien de tout cela n'est fait par l'étape 1 (`source seule`) :

1. **Porte disque** : C: doit repasser au-dessus de 12 % (règle du siège). L'image `v0.14.0` est
   déjà là ; `node:22-alpine` et le volume de données ne le sont pas.
2. **Annonce** sur le dashboard `machine` (prévenir Maintenance), puis mesure mémoire avant/après.
3. `cp sandbox.env.example sandbox.env`, puis remplir :
   `SANDBOX_WEBUI_SECRET_KEY` (chaîne aléatoire), `SANDBOX_POSTGRES_PASSWORD` et
   `SANDBOX_QDRANT_API_KEY` (repris d'un `.env` de tenant), `SANDBOX_MOCK_LLM_DIR` (le dossier
   `groupe-owui-qa/mock-llm` d'un checkout du dépôt de cours), `SANDBOX_ADMIN_EMAIL` /
   `SANDBOX_ADMIN_PASSWORD`.
4. Valider sans rien démarrer :
   `docker compose -p owui-sandbox -f docker-compose-sandbox.yaml --env-file sandbox.env config -q`
   (ne **pas** publier la sortie sans `-q` : elle contient le mot de passe PostgreSQL).
5. **Premier démarrage = reset** : `python scripts/sandbox-reset.py apply --yes`. Le script crée
   la base, démarre la pile, crée le compte admin et le jeu de démo, puis vérifie tout.
6. Preuve d'accès : `curl -s http://127.0.0.1:8099/health` → `{"status":true}` ; un chat répond
   `MOCK-ECHO: …`. Pour le nom public : fournir à IISManagement le backend `192.168.0.47:8099`
   et la preuve qu'il répond depuis po-2023.

## Usage courant : le reset

```bash
python scripts/sandbox-reset.py plan              # lecture seule : contenu du bac à sable + empreinte
python scripts/sandbox-reset.py apply --yes       # état d'usine + jeu de démo + vérifications
```

`plan` ne modifie rien. `apply` sans `--yes` refuse. Sans mode (ou avec `--help`), le script ne
fait rien. Codes de sortie : `0` tout est vert, `1` une vérification a échoué, `2` refus
(garde-fou), `3` erreur d'exécution (docker, psql, réseau).

Ce que `apply --yes` fait, dans l'ordre :

1. `docker compose down` du projet `owui-sandbox` (les deux conteneurs) ;
2. supprime le volume `owui-sandbox-data` (fichiers déposés, cache) ;
3. recrée la base `sandbox_db` (DROP puis CREATE UTF8 / C / template0) ;
4. supprime les collections Qdrant dont le nom commence par `owui-sandbox_` ;
5. redémarre la pile (le schéma est créé par les migrations au démarrage) ;
6. recrée le compte admin (premier inscrit = admin), rouvre les inscriptions selon
   `SANDBOX_ENABLE_SIGNUP` / `SANDBOX_DEFAULT_USER_ROLE` (la première inscription les referme
   d'elle-même chez OWUI), recrée la base de connaissances de démo avec le document
   `demo-zorblandia.txt` ;
7. vérifie `/health`, la liste des modèles (`mock-echo`, `mock-embed`), une réponse `MOCK-ECHO:`
   et une réponse `MOCK-RAG:` (la base de démo jointe au chat).

Garde-fous (le script refuse, code 2) : un `SANDBOX_URL` sous `myia.io` ou sur un port de
tenant ; un `docker-compose-sandbox.yaml` qui ne porte plus un des noms figés ; un
`SANDBOX_MOCK_LLM_DIR` sans `server.mjs` (Docker créerait un dossier vide à la place du montage).
Les bases des tenants et les collections `open-webui_*` ne sont jamais ciblées. Un secret n'est
jamais affiché : longueur + préfixe SHA-256.

## Durée de vie des données (TTL)

- **Rien n'est sauvegardé.** Le bac à sable est jetable par conception : ni dans les sauvegardes
  PostgreSQL des tenants (`OWUI-Tenants-Backup-Weekly` ne couvre que les 7 bases de production),
  ni ailleurs.
- **Une donnée vit jusqu'au prochain reset.** Sans action, elle reste (volume + base persistants).
  Aucun reset automatique n'est programmé.
- **Cadence recommandée** : un `apply --yes` avant chaque séance de cours (ou chaque semaine de
  cours) — comptes, conversations, fichiers et bases créés par les étudiants sont effacés et le
  jeu de démo revient.
- **Ce qu'on annonce aux étudiants** (et que le bandeau affiche) : « tout ce qui est écrit ici
  peut être effacé à tout moment ».

## Comptes et inscriptions

- La **première** inscription sur une base neuve devient admin (comportement d'OWUI) — c'est le
  compte `SANDBOX_ADMIN_*` créé par le reset.
- `SANDBOX_DEFAULT_USER_ROLE` : `pending` (un admin approuve chaque compte) ou `user` (le compte
  sert tout de suite). Défaut du fichier d'exemple : `pending`. Sur le **LAN seul**, `user` est le
  réglage de la suite du cours ; dès que le bac à sable a un **nom public**, garder `pending` —
  une inscription ouverte sur Internet reçoit des bots (mesuré sur les 7 tenants).

## Limites connues

- Les réponses viennent du mock : le bac à sable valide l'application (chat, RAG, outils, rôles),
  pas la qualité d'un modèle.
- `SANDBOX_QDRANT_URI` d'exemple = l'adresse publique que les tenants utilisent (elle passe par
  l'IIS de po-2023). L'alternative LAN (`http://host.docker.internal:6333`) n'est pas vérifiée :
  à mesurer au premier démarrage.
- Le script de reset n'a pas encore été exercé contre un bac à sable en marche (étape 1 = source
  seule) : son chemin `apply` sera validé à l'étape 3.
- Le mock est monté depuis un checkout du dépôt de cours : si ce checkout change de branche, le
  mock suit. Le garder sur `main`.
