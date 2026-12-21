# Changelog — Gnomy Weather (Linux / Flatpak)

## [Non publié]

### Modifié
- **Barre latérale séparée** : les cartes des villes et les champs d'itinéraire sont désormais dans deux conteneurs distincts, affichés exclusivement selon le bouton actif (Prévisions ou Itinéraire).
- **Itinéraire : 2 lignes côte à côte** — Départ/Arrivée sur une ligne, Date/heure départ et Date/heure arrivée sur l'autre.
- **Carte OSM plein écran** : suppression des marges sur la page itinéraire, la carte occupe désormais tout l'espace.
- **Bouton Fermer** sur l'écran itinéraire (icône `window-close-symbolic`).
- **Menu sandwich** : `Gtk.PopoverMenu` avec flèche, coins arrondis et ombre portée.

## [v1.7.0] — 2026-12-20

### Ajouté
- **Mode comparaison de villes** : glissez la carte d'une ville sur une autre dans la barre latérale pour afficher deux blocs météo côte à côte.
- **Arborescence par ville** dans la sidebar de comparaison : Prévisions (par défaut), Carte météo, Historique, Climat modélisé — déployable/masquable via une flèche à gauche de chaque carte.
- **Climat modélisé** : graphique en barres (soleil, brouillard, ciel variable, plafond nuageux, jours secs/humides, pluie mm) et rose des vents (16 secteurs), calculés sur l'historique archive Open-Meteo (7 derniers jours).
- Bouton **Retour** pour quitter la comparaison et reprendre l'affichage simple d'une seule ville.

### Modifié
- L'interface de comparaison utilise `content_stack` avec une page dédiée `comparison_page`.
- Les données de chaque ville comparée (prévisions + historique) sont chargées de manière asynchrone.
