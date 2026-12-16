# Conso Linky

Intégration Home Assistant qui lit la consommation de votre compteur Linky via [Conso API](https://conso.boris.sh). Elle expose la consommation sous forme de capteurs et l'ajoute au tableau de bord Énergie, avec jusqu'à 12 mois d'historique.

<img src="images/energie.png" width="420" alt="Consommation horaire dans le tableau Énergie (données fictives)"> <img src="images/capteurs.png" width="320" alt="Les six capteurs (données fictives)">

## Prérequis

- Home Assistant 2026.11 ou plus récent.
- Un compte Enedis avec **la collecte de la consommation horaire activée** (dans votre espace client Enedis). Sans elle, aucune donnée n'arrive après l'import initial.
- Un token Conso API.

## Récupérer le token

Rendez-vous sur [conso.boris.sh](https://conso.boris.sh), acceptez le partage des données sur le site d'Enedis, puis copiez le token affiché à la fin.

Le PRM (14 chiffres) est lu dans le token. Si le token en contient plusieurs, vous choisissez dans une liste.

Documentation : [conso.boris.sh/documentation](https://conso.boris.sh/documentation). Test du token : [conso.boris.sh/exemples](https://conso.boris.sh/exemples).

## Installation

**Via le Marketplace** : « Add from a GitHub link » avec `https://github.com/baptiste-mnh/ha-conso-linky`, puis redémarrez Home Assistant.

**Manuellement** : copiez le dossier `custom_components/conso_linky` dans le dossier `custom_components/` de votre configuration Home Assistant, puis redémarrez.

Dans les deux cas, allez dans Paramètres → Appareils et services → Ajouter une intégration → Conso Linky, puis collez le token.

## Tableau Énergie

Paramètres → Tableaux de bord → Énergie → Réseau électrique → Consommation, puis choisissez `Linky <PRM> consommation`.

La vue « Aujourd'hui » reste vide, car Enedis ne fournit pas de données en direct. Affichez la veille, la semaine ou le mois.

## Capteurs

| Nom | Contenu |
| --- | --- |
| Consommation du dernier jour | kWh. L'attribut `historique` contient les 31 derniers jours. |
| Consommation sur 7 jours | kWh |
| Consommation du mois | kWh |
| Consommation du mois dernier | kWh. L'attribut `complet` vaut `true` quand le dernier jour du mois est arrivé. |
| Retard des données | Nombre de jours |
| Dernière synchronisation | Date et heure de la dernière synchronisation |

### Exemple de carte

```yaml
type: entities
entities:
  - entity: sensor.linky_<prm>_consommation_du_dernier_jour
  - entity: sensor.linky_<prm>_consommation_sur_7_jours
  - entity: sensor.linky_<prm>_consommation_du_mois
  - entity: sensor.linky_<prm>_consommation_du_mois_dernier
  - entity: sensor.linky_<prm>_retard_des_donnees
  - entity: sensor.linky_<prm>_derniere_synchronisation
```

Remplacez `<prm>` par votre PRM. Les identifiants exacts des entités sont affichés sur la page de l'appareil.

## Bon à savoir

- Les données arrivent le lendemain au plus tôt, parfois 2 ou 3 jours plus tard.
- Un appel par jour en temps normal, à une heure fixe tirée entre 6h et 10h, pour respecter les règles de [Conso API](https://conso.boris.sh/blocage-ip). Trois au maximum, à l'installation ou pour rattraper un long retard. Redémarrer Home Assistant n'ajoute pas d'appel.
- Au-delà de 5 jours de retard, une alerte apparaît dans Paramètres → Réparations.
- Si Home Assistant est éteint plus de 21 jours, les jours manquants les plus anciens ne sont pas rattrapés.
- Supprimer l'intégration conserve les statistiques. Si vous la réinstallez, elles sont retrouvées et l'import n'est pas refait.

## Avertissement

Projet personnel, sans lien avec Enedis, Conso API ou Home Assistant. Cette intégration ne fait que relayer les données de Conso API, un service gratuit tenu par un tiers. Je ne suis responsable ni de sa disponibilité, ni de l'exactitude des données.

Votre token est stocké dans votre Home Assistant et n'est envoyé qu'à Conso API.

Un problème avec l'intégration ? [Ouvrez une issue ici](https://github.com/baptiste-mnh/ha-conso-linky/issues), pas chez Conso API.

## Licence

[MIT](LICENSE), fourni sans garantie.
