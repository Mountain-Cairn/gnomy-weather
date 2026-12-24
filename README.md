[<img width="1671" height="941" alt="down" src="https://github.com/user-attachments/assets/5c031e87-c3dc-4e69-86ba-abf0f36f39c0" />
](www.codefloe.com/Mountain-Cairn/gnomy-weather)

<details markdown='1'><summary>Details</summary>
  
Initially, I wanted to go with Codeberg. But since they restrict AI development, that couldn't happen. After that I tried GitLab. But they ask for a phone number and a credit card for pipelines and I DO NOT accept this.

You can still open Issues (and maybe P.R.s, but I don't know yet) on GitHub, which I will respond to, but to download the latest versions, you will need to go to CodeFloe. Obviously, I would prefer to manage everything on CodeFloe, but I can understand those who don't want countless accounts.

</details>

---

<img width="500" height="500" alt="2bf3f50c-e833-4d9e-aadb-cc12b489b071" src="https://github.com/user-attachments/assets/411cd2e5-933c-4366-92d8-abe6c6bacb36" />


# Gnomy Weather

<p align="center">
  <img src="linux-flatpak/src/welcome-logo.svg" alt="Gnomy Weather" width="360">
</p>

*Since december 2026*

Application météo de bureau pour Linux, développée en **Python**, **GTK4**
et **libadwaita**. Elle utilise les données et le géocodage d’Open-Meteo,
sans clé API.

> [!WARNING]
> Un Flatpak est prévu, mais seul un AppImage est diponible pour le moment !

<img width="636" height="357" alt="Ss1" src="https://github.com/user-attachments/assets/99a7a686-1b73-42f2-b3d4-6f91e0999fba" />

---

<img width="622" height="349" alt="Ss2" src="https://github.com/user-attachments/assets/89788715-bb9d-450e-98e5-b325487f5052" />

---
<img width="627" height="353" alt="Ss3" src="https://github.com/user-attachments/assets/bcca1853-8ba6-419e-ab38-9e83cafe5f34" />

### Description :

Il s’agit d’une application pour ordinateur qui affiche la météo actuelle et les prévisions des jours à venir. elle est conçue pour être agréable à utiliser : elle propose une liste de plusieurs villes, un mode comparaison, un suivi d’itinéraire et des couleurs qui s’adaptent au temps qu’il fait.

#### L’écran d’accueil et la première utilisation

Quand vous ouvrez l’application pour la première fois, une page d’accueil s’affiche tant que vous n’avez ajouté aucune ville. Un fond animé montre différents types de météo en tournant. Une barre de recherche vous permet de taper le nom d’une ville ; des suggestions apparaissent au fur et à mesure. Une fois une ville choisie, elle s’ajoute à votre liste et la météo s’affiche. Si les données ne sont pas disponibles, une page d’erreur vous propose de réessayer.

#### Vos villes

Vous pouvez enregistrer plusieurs villes, chacune avec son nom, son pays et sa position géographique. Une ville peut être sélectionnée dans une liste latérale pour voir sa météo. Vous pouvez aussi supprimer une ville d’un geste. Pour chaque ville, l’affiche montre l’icône météo, le nom, la température et les conditions, avec un fond qui change selon le temps.

#### Les informations météo

L’application affiche pour chaque ville :

- la température actuelle, l’humidité, la pression, le vent, l’UV et les nuages ;
- si il fait jour ou nuit ;
- les prévisions heure par heure pour les 24 heures à venir ;
- les prévisions jour par jour pour les 15 jours à venir (température maximale et minimale, risque de pluie, vent) ;
- la qualité de l’air sur 7 jours ;
- l’historique des 15 derniers jours ;
- des alertes simples : canicule, fortes chaleurs, froid ou froid extrême.

Vous pouvez passer d’un affichage en degrés Celsius à Fahrenheit à tout moment.

#### Itinéraire et météo sur le trajet

Une page dédiée vous permet de préparer un voyage en voiture. Vous indiquez un départ et une arrivée, et le programme calcule l’itinéraire, la distance et la durée. Une carte en ligne montre le tracé avec les points de départ et d’arrivée. Vous pouvez ajouter des étapes intermédiaires en cliquant sur la carte.

Le programme indique aussi la météo le long du parcours : température, pluie récente et altitude apparaissent quand vous survolez la carte avec la souris. Vous pouvez zoomer, rechercher une adresse ou recentrer la vue.

#### Comparer deux villes

En déplaçant deux villes de votre liste l’une vers l’autre avec la souris, vous activez un mode comparaison. Les deux villes s’affichent côte à côte avec leurs icônes, noms, conditions et températures. Vous pouvez ensuite consulter ensemble leurs prévisions sur 15 jours, leur historique, leur carte météo et leur climat. Des graphiques montrent par exemple le nombre de jours ensoleillés ou pluvieux, et une rose des vents indique les directions du vent. Une petite fenêtre permet de voir les températures heure par heure pour un jour choisi.

### Apparence

Le programme propose un thème clair ou un thème sombre, avec un menu pour choisir. Les couleurs du fond s’adaptent à la météo et à la luminosité, et le texte reste toujours lisible. Plusieurs raccourcis au clavier permettent de rafraîchir les données, de rechercher une ville ou de quitter l’application rapidement. Vos réglages et vos villes sont enregistrés pour la prochaine utilisation.

# ET PLUS ENCORE À VENIR !
###### Toutefois je me concentrerai dans un premier temps à tenter de corriger les problèmes déjà existants avant d'en créer (trop) de nouveaux !

---

## Licence

Le code est sous licence LGPL-3.0-or-later ; voir [`LICENSE`](LICENSE) et
[`LICENSE_ADDITIONAL`](LICENSE_ADDITIONAL).
