#include <rclcpp/rclcpp.hpp>
#include <thread>
struct Owner {
  long pad = 0;
  int value = 0;
  void run(rclcpp::Node &node) {
    auto timer = node.create_wall_timer(std::chrono::milliseconds(10), [this] { ++value; });
    std::thread worker([this] { --value; });
    worker.join();
  }
};
int main() { Owner owner; rclcpp::Node node("gate"); owner.run(node); }
