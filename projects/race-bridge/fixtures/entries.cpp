#include <mutex>
#include <shared_mutex>
std::shared_mutex gate;
int payload;
void helper() {
  ++payload;
}
void guarded() {
  std::unique_lock<std::shared_mutex> held(gate);
  helper();
}
void reader() {
  std::shared_lock<std::shared_mutex> held(gate);
  helper();
}
void unguarded() {
  helper();
}
void maybe(bool take) {
  if (take) {
    gate.lock();
  }
  helper();
}
void local() {
  std::mutex mutex;
  std::lock_guard<std::mutex> guard(mutex);
  helper();
}
void manual() {
  gate.lock_shared();
  ++payload;
  gate.unlock_shared();
  ++payload;
}
