# Changelog — Gnomy Weather (Linux / Flatpak)

## [Non publié]

### Ajouté
- **Bouton collapser / déplier la sidebar** (icône GTK4 `go-previous/go-next-symbolic`), avec mise à jour automatique de l'icône selon l'état.
- **Regroupement des champs itinéraire** : Départ + Date/heure départ sur une ligne (séparateur vertical), Arrivée + Date/heure arrivée sur la suivante.

### Modifié
- **Sidebar resserrée** équivalente à GNOME Files (Nautilus) : `min-sidebar-width` 220 / `max` 280 / fraction 0.25 (et 240px en comparaison).
- **Itinéraire** : le titre est centré et partage le style des autres écrans.

### Corrigé
- **Switcher Prévisions/Itinéraire** : icônes corrigées (`view-sort-symbolic`, `map-view-symbolic`) car `object-route-symbolic` n'existe pas en GTK4 ; ancré en bas de la sidebar par un espaceur.
- **Popover menu sandwich** : marges et padding ajustés pour éviter les angles noirs et améliorer la visibilité de la flèche.
- **Ajout de points de passage itinéraire** : clic sur la carte OSM ajoute un waypoint et recalcule l'itinéraire via OSMR (avec support multi-waypoints).

## [v1.7.0] — 2026-12-20

### Ajouté
- **Bulle météo hover sur carte OSM** : icône météo, température, pluie récente (quantité + heure) et altitude à la position de la souris, dans un `Gtk.Popover` compact intégré GTK4 (thème clair/sombre, bordure, ombre, typographie adaptée).
- **Arborescence partagée en comparaison** : une seule arborescence (Prévisions / Carte météo / Historique / Climat modélisé) pilote les deux villes côte à côte en même temps.
- **Prévisions quotidiennes étendues à 15 jours** (au lieu de 7) dans la comparaison et l'historique.
- **Popup détail quotidien** : cliquer sur un jour ouvre une bulle avec le graphique horaire des températures (Cairo) pour ce jour.

### Modifié
- **Barre latérale séparée** : les cartes des villes et les champs d'itinéraire sont désormais dans deux conteneurs distincts, affichés exclusivement selon le bouton actif (Prévisions ou Itinéraire).
- **Itinéraire : 2 lignes côte à côte** — Départ/Arrivée sur une ligne, Date/heure départ et Date/heure arrivée sur l'autre.
- **Carte OSM plein écran** : suppression des marges sur la page itinéraire, la carte occupe désormais tout l'espace.
- **Bouton Fermer** sur l'écran itinéraire (icône `window-close-symbolic`).
- **Menu sandwich** : `Gtk.PopoverMenu` avec flèche, coins arrondis et ombre portée.
- **Flèche arborescence comparaison** : `Gtk.Image` pan-down/pan-up-symbolic (remplace `Gtk.Arrow` invisible).

### Corrigé
- **Glisser-déposer villes** : `Gtk.DropController` (inexistant en GTK4) remplacé par `Gtk.DropTarget` avec contenu `text/plain;charset=utf-8`.
- **CSS invalide** : suppression des deux `overflow: hidden` qui vidaient la liste des villes.
- **Bouton "Calculer l'itinéraire"** ajouté (manquant dans le .ui).
- **Carte OSM** : le panel météo ne supplante plus la carte ; une bulle suit la souris sur l'itinéraire (`Gtk.Popover` + `Gtk.EventControllerMotion`).

## [v1.7.0] — 2026-12-20

### Ajouté
- **Mode comparaison de villes** : glissez la carte d'une ville sur une autre dans la barre latérale pour afficher deux blocs météo côte à côte.
- **Arborescence par ville** dans la sidebar de comparaison : Prévisions (par défaut), Carte météo, Historique, Climat modélisé — déployable/masquable via une flèche à gauche de chaque carte.
- **Climat modélisé** : graphique en barres (soleil, brouillard, ciel variable, plafond nuageux, jours secs/humides, pluie mm) et rose des vents (16 secteurs), calculés sur l'historique archive Open-Meteo (7 derniers jours).
- Bouton **Retour** pour quitter la comparaison et reprendre l'affichage simple d'une seule ville.

### Modifié
- L'interface de comparaison utilise `content_stack` avec une page dédiée `comparison_page`.
- Les données de chaque ville comparée (prévisions + historique) sont chargées de manière asynchrone.
