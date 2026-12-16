#include <rclcpp/rclcpp.hpp>
#include <rcl_interfaces/msg/parameter_event.hpp>

int received;
void receive(rcl_interfaces::msg::ParameterEvent::ConstSharedPtr) { ++received; }
int main(int argc,char** argv) {
    rclcpp::init(argc,argv);
    auto node=std::make_shared<rclcpp::Node>("sub");
    auto sub=node->create_subscription<rcl_interfaces::msg::ParameterEvent>("events",10,receive);
    rclcpp::executors::MultiThreadedExecutor e(rclcpp::ExecutorOptions(),2);
    e.add_node(node);
    e.spin();
}
