#include <pthread.h>

int g_rcutils_logging_probe;
int shared;
int *escaped;

void initialize() { shared = 1; }
void repeated() { ++shared; }

struct Local { int n; };
void *worker(void *payload) {
    Local local{};
    local.n = 7;
    Local published{};
    escaped = &published.n;
    published.n = 9;
    ++shared;
    ++g_rcutils_logging_probe;
    ++*static_cast<int *>(payload);
    return nullptr;
}

int main() {
    int captured = 0;
    pthread_t thread;
#ifdef LOOP
    for (int i = 0; i < 2; ++i) {
#endif
        initialize();
        repeated();
        pthread_create(&thread, nullptr, worker, &captured);
        repeated();
        ++captured;
        ++g_rcutils_logging_probe;
        pthread_join(thread, nullptr);
#ifdef LOOP
    }
#endif
}
