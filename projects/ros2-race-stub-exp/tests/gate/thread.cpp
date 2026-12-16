#include <thread>
struct Owner { long pad; int value; };
int main() {
  Owner owner{};
  std::thread worker([&owner] { ++owner.value; });
  worker.join();
}
