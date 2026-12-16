#include <pthread.h>
#include <atomic>
int shared_count;
std::atomic<int> observed;
void access_count() { ++shared_count; }
void* child(void*) {
    access_count();
    observed.store(1, std::memory_order_relaxed);
    return nullptr;
}
int main() {
    pthread_t worker;
    pthread_create(&worker,nullptr,child,nullptr);
    access_count();
    pthread_join(worker,nullptr);
}
