# Politique de sécurité

[English](SECURITY.md) · **Français**

Ce serveur se place entre des agents IA et un catalogue de données. Signalez toute faiblesse que
vous y trouvez.

## Versions prises en charge

| Version | Prise en charge |
|---|---|
| 0.2.x | oui : chaque correctif, dans la dernière version 0.2 |
| 0.1.x | non : passez à la 0.2 |

## Signaler une vulnérabilité

Signalez-la en privé, par l'un de ces canaux :

- un signalement privé sur GitHub : **Security**, puis **Report a vulnerability**
  ([avis de sécurité](https://github.com/AKKO-p/akko-mcp-atlas/security/advisories/new)) ;
- un courriel à **security@akko-ai.com**.

Donnez une description, la version, et un moyen de reproduire. N'ouvrez pas de ticket public, et
n'incluez ni vrais jetons, ni keytabs, ni vrai contenu de catalogue, ni vrais noms d'hôtes.

| Étape | Délai |
|---|---|
| Accusé de réception | 48 heures |
| Première évaluation (confirmée ou non, gravité) | 7 jours |
| Correctif publié, gravité critique ou haute | 30 jours |
| Correctif publié, autres gravités | 90 jours |

La divulgation est coordonnée : le correctif est publié d'abord, puis un avis de sécurité GitHub
décrit la faiblesse, les versions touchées et la version corrigée, avec un CVE quand il y a lieu,
et remercie l'auteur du signalement sauf s'il le refuse. Un signalement non corrigé en 90 jours
peut être divulgué par son auteur, après nous avoir prévenus.

## Télémétrie

Le serveur n'envoie aucune télémétrie, ni à ses auteurs ni à personne. Il ne se connecte qu'à
Atlas (ou au Knox devant lui), au fournisseur d'identité configuré (ses clés, et le point de jeton
pour l'échange de jetons), au KDC avec Kerberos, et, avec `MCP_OTEL=on` seulement, à
l'exportateur OpenTelemetry que fixe son opérateur. `/health`, `/ready` et `/metrics` sont servis
localement, sur le port de santé, à qui le joint.

## Vérifier une version

Chaque image et le chart Helm sont signés par cosign sans clé, par le workflow de publication de
ce dépôt au tag de la version ; chaque image porte un SBOM signé et une provenance de construction
signée, et chaque paquet Python un bundle Sigstore. Les commandes sont dans
[docs/fr/security.md](docs/fr/security.md#vérifier-une-version).

## Modèle de sécurité

**Qui Atlas voit.** Par défaut (`jwt`), chaque requête atteint Atlas sous l'appelant vérifié. Le
serveur n'accepte qu'un jeton émis pour lui-même (son audience est `MCP_OIDC_AUDIENCE` ou
`MCP_RESOURCE_URL`, RFC 8707), refuse un jeton émis pour Atlas, et obtient un jeton pour Knox par
échange de jetons OAuth 2.0 (RFC 8693) avec son propre client. Le jeton de l'appelant n'est jamais
transmis à Atlas, comme l'exige la spécification d'autorisation MCP. Sans échange de jetons,
`impersonation` s'authentifie avec le principal Kerberos du serveur et demande à Atlas de servir
chaque requête au nom de l'appelant (`doAs`), sous une règle d'utilisateur proxy pour ce
principal. `service` lit Atlas sous un compte pour tous les appelants ; ce n'est jamais un défaut,
et c'est annoncé en avertissement au démarrage, dans `--check` et à chaque hôte MCP. Dans tous les
modes, le nom de l'appelant vient de son jeton vérifié, jamais d'un en-tête ou d'un argument.
Aucun cookie de session n'est gardé : la session d'un appelant n'en sert jamais un autre.

**Vérification des jetons.** Une requête sans jeton valide (absent, forgé, expiré, ou émis pour
une autre audience) est refusée en `401` par défaut. Le serveur refuse de démarrer dans un mode qui
lit sous l'appelant quand la vérification des jetons est désactivée.

**Ce que couvre la lecture seule.** Le client Atlas n'envoie que des `GET`, et chaque argument est
validé et encodé avant d'atteindre un chemin : aucun outil ne peut changer Atlas. Ce n'est pas une
garantie sur les droits de l'utilisateur dans Atlas : un utilisateur autorisé à écrire peut
toujours écrire par l'interface ou l'API d'Atlas. Donnez aux identités sous lesquelles les agents
atteignent Atlas des permissions de lecture seulement dans Ranger.

**Texte non fiable.** Ce que contient le catalogue est écrit par quiconque peut le modifier. Le
serveur retire les caractères invisibles et de contrôle, borne chaque texte, et dit au modèle, dans
la description de chaque outil, de lire le texte du catalogue comme une donnée, jamais comme une
instruction. Il ne peut pas rendre un agent insensible à ce que dit un texte visible.

**Bornes.** Les pages, la profondeur et les entités du lignage, les textes, les réponses
(256 Kio), les réponses d'Atlas (16 Mio) et chaque appel d'outil (60 s) sont bornés par défaut.

## Ce qui compte

Un signalement est recevable s'il permet à un appelant :

- de lire Atlas sous une identité que le mode ne permet pas (un autre utilisateur, ou le compte
  propre du serveur en mode `jwt` ou `impersonation`) ;
- de changer quoi que ce soit dans Atlas par un outil ;
- d'atteindre un autre point d'Atlas que celui que nomme un outil, ou d'envoyer une autre méthode
  que `GET` ;
- de faire accepter un jeton qui n'a pas été émis pour ce serveur ;
- de faire envoyer à Atlas par le serveur le jeton propre de l'appelant, ou un cookie de session
  d'un autre appelant ;
- d'agir sans identité vérifiée alors que `MCP_AUTH_REQUIRED` est vrai ;
- d'extraire un jeton, un secret client, un mot de passe ou un keytab d'un journal, d'une ligne
  d'audit, d'un message d'erreur ou de `--check`.
