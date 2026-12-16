#include <functional>
int shared;
void schedule(const std::function<void()> &);
int main() {
  schedule([] { ++shared; });
  --shared;
}
