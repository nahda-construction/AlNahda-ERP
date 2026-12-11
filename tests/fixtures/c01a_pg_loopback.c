#include <arpa/inet.h>
#include <signal.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

static void transfer(int input, int output) {
    char buffer[8192];
    ssize_t length;
    while ((length = read(input, buffer, sizeof buffer)) > 0) {
        for (ssize_t sent = 0; sent < length;) {
            ssize_t written = write(output, buffer + sent, length - sent);
            if (written <= 0) return;
            sent += written;
        }
    }
    shutdown(output, SHUT_WR);
}

int main(void) {
    signal(SIGCHLD, SIG_IGN);
    signal(SIGPIPE, SIG_IGN);
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in bridge = {.sin_family = AF_INET, .sin_port = htons(5433)};
    struct sockaddr_in postgres = {.sin_family = AF_INET, .sin_port = htons(5432),
                                  .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (bind(listener, (void *)&bridge, sizeof bridge) || listen(listener, 32)) return 1;
    for (;;) {
        int client = accept(listener, NULL, NULL);
        if (client < 0) return 1;
        if (fork() == 0) {
            close(listener);
            int server = socket(AF_INET, SOCK_STREAM, 0);
            if (connect(server, (void *)&postgres, sizeof postgres)) _exit(1);
            if (fork() == 0) {
                transfer(client, server);
                _exit(0);
            }
            transfer(server, client);
            _exit(0);
        }
        close(client);
    }
}
