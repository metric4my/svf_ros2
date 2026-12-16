#include <rclcpp/rclcpp.hpp>
#include <example_interfaces/msg/int64.hpp>
long latest;
void consume(example_interfaces::msg::Int64::ConstSharedPtr msg) {
  latest = msg->data;
}
int main() {
  rclcpp::Node node("sub");
  auto sub=node.create_subscription<example_interfaces::msg::Int64>("count", 10, consume);
}
