#!/bin/sh
# Construction et installation locale du Flatpak Gnomy Weather (Linux bureau).
# Prérequis : flatpak + flatpak-builder (ex. sudo apt install flatpak flatpak-builder)
set -eu

cd "$(dirname "$0")"

flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install -y --user flathub org.gnome.Platform//46 org.gnome.Sdk//46

flatpak-builder --user --install --force-clean build-dir org.gnomyweather.GnomyWeather.yml

echo "Lancement : flatpak run org.gnomyweather.GnomyWeather"
