#include <pthread.h>
#include <mutex>
#include <shared_mutex>
std::mutex m, second;
std::shared_mutex rw;
pthread_mutex_t pm = PTHREAD_MUTEX_INITIALIZER;
int deferred, held, early, joined, tried, after_try, thrown, outside, posix, naked;
int inner, scoped, raw, acquired, after_guard, mixed, uncertain, caught;
int multi_context, owned, failed_try, after_raii, aliased, unchecked, direct_shared;
extern void opaque();
void both() { ++multi_context; }
void indirect_release(std::mutex &ref) { ref.unlock(); }
void may_throw(bool b) { if (b) throw 1; }
void helper() { ++inner; }
void exercise(bool flag) {
  {
    std::unique_lock<std::mutex> u(m, std::defer_lock);
    ++deferred;
    u.lock();
    ++held;
    helper();
    u.unlock();
    ++early;
    if (flag) u.lock();
    ++joined;
  }
  ++after_guard;
  { std::lock_guard<std::mutex> g(m); both(); }
  both();
  {
    std::unique_lock<std::mutex> u(m, std::try_to_lock);
    if (u.owns_lock()) ++owned;
    else ++failed_try;
  }
  ++after_raii;
  m.lock();
  indirect_release(m);
  ++aliased;
  rw.lock_shared();
  ++direct_shared;
  rw.unlock_shared();
  pthread_mutex_lock(&pm);
  ++unchecked;
  pthread_mutex_unlock(&pm);
  {
    std::unique_lock<std::mutex> u(m, std::defer_lock);
    if (u.try_lock()) ++tried;
    ++after_try;
  }
  try {
    std::lock_guard<std::mutex> g(m);
    may_throw(flag);
    ++thrown;
  } catch (...) { ++caught; }
  ++outside;
  if (pthread_mutex_lock(&pm)==0) {
    ++posix;
    pthread_mutex_unlock(&pm);
  }
  ++naked;
  { std::scoped_lock guard(m,second); ++scoped; }
  m.lock();
  ++raw;
  m.unlock();
  if (m.try_lock()) { ++acquired; m.unlock(); }
  if (flag) { std::unique_lock<std::shared_mutex> l(rw); ++mixed; }
  else { std::shared_lock<std::shared_mutex> l(rw); ++mixed; }
  { std::lock_guard<std::mutex> g(m); opaque(); ++uncertain; }
}
void *child(void *p) { exercise(p != nullptr); return nullptr; }
int main(int argc, char**) {
  pthread_t t;
  pthread_create(&t,nullptr,child,nullptr);
  exercise(argc > 1);
  pthread_join(t,nullptr);
}
