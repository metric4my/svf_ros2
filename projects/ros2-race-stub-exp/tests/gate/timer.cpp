#include <rclcpp/rclcpp.hpp>
struct Owner {
  int value = 0;
  rclcpp::TimerBase::SharedPtr timer;
  void install(rclcpp::Node &node) {
    auto callback = [this] { ++value; };
    timer = node.create_wall_timer(std::chrono::milliseconds(10), callback);
#ifdef SYNC
    callback();
#endif
  }
};
int main() { rclcpp::Node node("gate"); Owner owner; owner.install(node); }
