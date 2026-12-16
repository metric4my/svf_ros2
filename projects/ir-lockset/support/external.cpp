// Concrete possible implementation of the intentionally opaque library.
// Compile separately, never include it in the analyzer's user TU.
#include <mutex>
using Unique = std::unique_lock<std::mutex>;
extern std::mutex m;
bool invalid_preconditions = false;
void redirect(Unique &u, std::mutex &alt) { u = Unique(alt, std::defer_lock); }
void consume(Unique &u) { u.unlock(); }
static void unlock() { m.unlock(); }
void (*unknown_fn)() = unlock;
