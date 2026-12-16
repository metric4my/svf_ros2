// Static-analysis fixtures only. Invalid adopt preconditions are intentional.
#include <pthread.h>
#include <mutex>
#include <utility>
using Unique = std::unique_lock<std::mutex>;
struct State { int count; };
struct Node {
  std::mutex m;
  int count;
  State *state;
  void f(Node *peer) { std::lock_guard<std::mutex> g(m); peer->g(); }
  void g() {
    ++count; // probe cross_call
  }
  void merge(Node *other) {
    std::lock_guard<std::mutex> g(m);
    ++other->count; // probe other_arg
    ++state->count; // probe indirect_field
  }
};
State shared{};
Node left{{},0,&shared}, right{{},0,&shared}, peer{};
std::mutex m, x, y;
int rebound, guard_adopt, unique_adopt, adopt_after_try, released, swapped, moved;
int by_ref, escaped, rec, deep, opaque_call, after_release, recursive_body, deep_body;
int nested, positive, positive_unique, after_move, after_swap;
extern void redirect(Unique &, std::mutex &);
extern void consume(Unique &);
extern void (*unknown_fn)();
#include "../support/forward.hpp"
extern bool invalid_preconditions;
void app_forward(Unique &u, std::mutex &alt) { forward_guard(u,alt); }
void drop(Unique &u) { u.unlock(); }
void recurse(int n) {
  if (n) recurse(n-1);
  else m.unlock();
  ++recursive_body; // probe recursive_body
}
template<int N> void descend() { descend<N-1>(); }
template<> void descend<0>() {
  m.unlock();
  ++deep_body; // probe deep_body
}
void adversary(Node &owner, std::mutex &alt) {
  {
    Unique u(m, std::defer_lock);
    // The external implementation may replace u with Unique(alt, std::defer_lock).
    forward_guard(u,alt);
    u.lock();
    ++rebound; // probe rebound
  }
  {
    Unique u(m, std::defer_lock);
    app_forward(u,alt);
    u.lock();
    ++nested; // probe nested
  }
  owner.f(&peer);
  owner.merge(&peer);
  if (invalid_preconditions) {
    std::lock_guard<std::mutex> g(m,std::adopt_lock);
    ++guard_adopt; // probe guard_adopt
  }
  if (invalid_preconditions) {
    Unique u(m,std::adopt_lock);
    ++unique_adopt; // probe unique_adopt
  }
  if (invalid_preconditions) {
    (void)m.try_lock();
    Unique u(m,std::adopt_lock);
    if (u.owns_lock()) ++adopt_after_try; // probe adopt_after_try
  }
  {
    Unique u(m);
    auto *p=u.release();
    ++released; // probe released
    p->unlock();
    ++after_release; // probe after_release
  }
  {
    Unique u(m), v(alt,std::defer_lock);
    u.swap(v);
    v.unlock();
    ++swapped; // probe swapped
    u.lock();
    ++after_swap; // probe after_swap
  }
  {
    Unique u(m);
    Unique v(std::move(u));
    v.unlock();
    ++moved; // probe moved
    u=Unique(alt);
    ++after_move; // probe after_move
  }
  {
    Unique u(m);
    drop(u);
    ++by_ref; // probe by_ref
  }
  {
    Unique u(m);
    consume(u);
    ++escaped; // probe escaped
  }
  m.lock();
  recurse(2);
  ++rec; // probe rec
  m.lock();
  descend<36>();
  ++deep; // probe deep
  m.lock();
  unknown_fn();
  ++opaque_call; // probe opaque_call
  {
    m.lock();
    Unique u(m,std::adopt_lock);
    ++positive_unique; // probe positive_unique
  }
  m.lock();
  std::lock_guard<std::mutex> g(m,std::adopt_lock);
  ++positive; // probe positive
}
void *worker(void*) { adversary(left,x); return nullptr; }
int main() {
  pthread_t t;
  pthread_create(&t,nullptr,worker,nullptr);
  adversary(right,y);
  pthread_join(t,nullptr);
}
