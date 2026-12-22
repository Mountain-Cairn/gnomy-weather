/* Lanceur ELF pour l'AppImage Gnomy Weather.
 *
 * Pourquoi un binaire C et pas un script shell ?
 * linuxdeploy determine les bibliotheques a embarquer en suivant les
 * dependances ELF de l'executable principal : un executable lie a
 * GTK4/libadwaita lui permet de copier libgtk-4, libadwaita et leurs
 * dependances dans l'AppDir. Au lancement, ce lanceur retrouve son
 * chemin dans le montage AppImage et execute l'interpreteur Python
 * embarque (ou celui de l'hote a defaut) sur l'application GTK4.
 */
#define _GNU_SOURCE 1
#include <gtk/gtk.h>
#include <adwaita.h>

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void set_env_append(const char *name, const char *value) {
    const char *old = getenv(name);
    char *joined = NULL;
    if (old != NULL && old[0] != '\0') {
        if (asprintf(&joined, "%s:%s", value, old) < 0) {
            return;
        }
        setenv(name, joined, 1);
        free(joined);
    } else {
        setenv(name, value, 1);
    }
}

int main(int argc, char **argv) {
    /* Reference les bibliotheques pour que l'editeur de liens les conserve
       (dependances embarquees par linuxdeploy) sans rien afficher. */
    volatile int linked = (int)gtk_get_major_version() + (int)adw_get_major_version();
    (void)linked;

    char exe[PATH_MAX];
    ssize_t len = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (len < 0) {
        exe[0] = '\0';
        strncpy(exe, argv[0], sizeof(exe) - 1);
    } else {
        exe[len] = '\0';
    }

    /* exe = <racine>/usr/bin/gnomy-weather : remonter a la racine
       (3 coupes : /gnomy-weather, /bin, /usr).
       APPDIR (défini par le runtime AppImage) est prioritaire car plus
       robuste que le calcul depuis /proc/self/exe. */
    char root[PATH_MAX];
    const char *appdir = getenv("APPDIR");
    if (appdir != NULL && appdir[0] != '\0') {
        strncpy(root, appdir, sizeof(root) - 1);
        root[sizeof(root) - 1] = '\0';
    } else {
        strncpy(root, exe, sizeof(root) - 1);
        root[sizeof(root) - 1] = '\0';
        for (int i = 0; i < 3; i++) {
            char *slash = strrchr(root, '/');
            if (slash != NULL) {
                *slash = '\0';
            }
        }
        if (root[0] == '\0') {
            strncpy(root, ".", sizeof(root));
        }
    }

    char script[PATH_MAX], bundled_python[PATH_MAX], home[PATH_MAX];
    char typelib_path[PATH_MAX], data_dirs[PATH_MAX];
    snprintf(script, sizeof(script), "%s/usr/lib/gnomy-weather/gnomy-weather.py", root);
    snprintf(bundled_python, sizeof(bundled_python), "%s/usr/bin/python3", root);
    snprintf(home, sizeof(home), "%s/usr", root);
    snprintf(typelib_path, sizeof(typelib_path), "%s/usr/lib/girepository-1.0", root);
    snprintf(data_dirs, sizeof(data_dirs), "%s/usr/share", root);

    const char *python = "python3";
    if (access(bundled_python, X_OK) == 0) {
        python = bundled_python;
        setenv("PYTHONHOME", home, 1);
    }
    set_env_append("GI_TYPELIB_PATH", typelib_path);
    set_env_append("XDG_DATA_DIRS", data_dirs);
    /* WebKitGTK : eviter le crash "Could not create default EGL display" */
    setenv("WEBKIT_DISABLE_DMABUF_RENDERER", "1", 1);
    setenv("WEBKIT_DISABLE_COMPOSITING_MODE", "1", 1);

    char **new_argv = calloc((size_t)argc + 2, sizeof(char *));
    if (new_argv == NULL) {
        return 1;
    }
    new_argv[0] = (char *)python;
    new_argv[1] = script;
    for (int i = 1; i < argc; i++) {
        new_argv[i + 1] = argv[i];
    }
    new_argv[argc + 1] = NULL;

    execvp(python, new_argv);
    perror("gnomy-weather: impossible de lancer python3");
    return 1;
}
