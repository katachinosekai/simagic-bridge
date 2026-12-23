#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char *argv[])
{
    char launcher[PATH_MAX];
    char script[PATH_MAX];
    ssize_t length = readlink("/proc/self/exe", launcher, sizeof(launcher) - 1);
    if (length < 0 || (size_t)length >= sizeof(launcher) - 1) {
        fputs("Simagic Bridge: cannot locate the executable.\n", stderr);
        return EXIT_FAILURE;
    }
    launcher[length] = '\0';
    char *filename = strrchr(launcher, '/');
    if (filename == NULL) {
        fputs("Simagic Bridge: cannot locate the application directory.\n", stderr);
        return EXIT_FAILURE;
    }
    *filename = '\0';
    int written = snprintf(script, sizeof(script), "%s/app/setup_bootstrap.py", launcher);
    if (written < 0 || (size_t)written >= sizeof(script)) {
        fputs("Simagic Bridge: the application path is too long.\n", stderr);
        return EXIT_FAILURE;
    }

    char **command = calloc((size_t)argc + 2, sizeof(*command));
    if (command == NULL) {
        perror("Simagic Bridge");
        return EXIT_FAILURE;
    }
    command[0] = "/usr/bin/python3";
    command[1] = script;
    for (int argument = 1; argument < argc; argument++)
        command[argument + 1] = argv[argument];
    execv(command[0], command);
    if (errno == ENOENT) {
        command[0] = "python3";
        execvp(command[0], command);
    }
    perror("Simagic Bridge: python3");
    free(command);
    return EXIT_FAILURE;
}
