#include <mutex>
#include <pthread.h>

struct Node;
extern void unknown_node(Node *);
extern void unknown_mutex(std::mutex *);
extern void unknown_guard(std::unique_lock<std::mutex> &);
extern void (*indirect)(std::mutex *);
std::mutex *published;
void drop(std::mutex &m) { m.unlock(); }
void forward(std::mutex *m) { unknown_mutex(m); }
void publish(std::mutex *m) { published=m; }
int twice(int a) { return a+a; }
int read_only(int a) { return twice(a); }
void recurse(std::mutex &m,int n) {
  if(n) recurse(m,n-1);
  else m.unlock();
}
struct Node {
  std::mutex m;
  int good, via_this, via_ref, external_this, external_mutex, external_guard;
  int escaped, indirect_write, recursive, cross;
  int inside, overwritten, copied, helper_value, after_helper, local_copy;
  void release() {
    m.unlock();
    ++inside; // check inside
  }
  void mutate() {
    ++helper_value; // check helper_value
  }
  void g() {
    ++cross; // check cross
  }
  void f(Node &other) {
    std::lock_guard<std::mutex> guard(m);
    other.g();
  }
  void exercise() {
    {
      std::lock_guard<std::mutex> guard(m);
      good += read_only(2); // check good
    }
    {
      std::lock_guard<std::mutex> guard(m);
      mutate();
      ++after_helper; // check after_helper
      char bytes[8];
      __builtin_memset(bytes, 0, sizeof bytes);
      ++local_copy; // check local_copy
    }
    // Analysis-only guard corruption probes. Never execute these fixtures.
    {
      std::unique_lock<std::mutex> u(m);
      __builtin_memset(&u, 0, sizeof u);
      ++overwritten; // check overwritten
    }
    {
      std::unique_lock<std::mutex> u(m);
      char bytes[sizeof u]{};
      __builtin_memcpy(&u, bytes, sizeof u);
      ++copied; // check copied
    }
    m.lock();
    release();
    ++via_this; // check via_this
    m.lock();
    drop(m);
    ++via_ref; // check via_ref
    m.lock();
    unknown_node(this);
    ++external_this; // check external_this
    m.lock();
    forward(&m);
    ++external_mutex; // check external_mutex
    {
      std::unique_lock<std::mutex> u(m);
      unknown_guard(u);
      ++external_guard; // check external_guard
    }
    m.lock();
    publish(&m);
    ++escaped; // check escaped
    m.unlock();
    m.lock();
    indirect(&m);
    ++indirect_write; // check indirect_write
    m.lock();
    recurse(m,2);
    ++recursive; // check recursive
  }
};
Node data, a, b;
void *worker(void *) { data.exercise(); a.f(data); return nullptr; }
int main() {
  pthread_t t;
  pthread_create(&t,nullptr,worker,nullptr);
  data.exercise();
  b.f(data);
  pthread_join(t,nullptr);
}

// Module-local receiver, only a direct stack caller. No escaping receiver or guard.
extern void opaque_service();
namespace {
struct Private {
  std::mutex m;
  int value;
  void tick() {
    std::lock_guard<std::mutex> guard(m);
    opaque_service();
    ++value;
  }
};
}
void isolated_probe() {
  Private local{};
  local.tick();
}
