<img width="500" height="500" alt="2bf3f50c-e833-4d9e-aadb-cc12b489b071" src="https://github.com/user-attachments/assets/411cd2e5-933c-4366-92d8-abe6c6bacb36" />


# Gnomy Weather

<p align="center">
  <img src="linux-flatpak/src/welcome-logo.svg" alt="Gnomy Weather" width="360">
</p>

Application météo de bureau pour Linux, développée en **Python**, **GTK4**
et **libadwaita**. Elle utilise les données et le géocodage d’Open-Meteo,
sans clé API.

Ce dépôt contient l’application GTK4 ainsi que ses paquets **Flatpak** et
**AppImage**.

## Lancer depuis les sources

Sur une distribution avec GTK4, libadwaita et PyGObject installés :

```sh
cd linux-flatpak/src
python3 gnomy-weather.py
```

## Construire

Les scripts et instructions de construction sont dans
[`linux-flatpak/README.md`](linux-flatpak/README.md).

```sh
cd linux-flatpak
./build.sh
```

## Tests

```sh
python3 -m unittest discover -s linux-flatpak/tests -v
```

## Licence

Le code est sous licence LGPL-3.0-or-later ; voir [`LICENSE`](LICENSE) et
[`LICENSE_ADDITIONAL`](LICENSE_ADDITIONAL).
