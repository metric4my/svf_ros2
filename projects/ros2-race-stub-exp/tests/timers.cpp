#include <rclcpp/rclcpp.hpp>
#include <chrono>
#include <memory>

int shared_count;
void first() { ++shared_count; }
void second() { --shared_count; }

// The external declaration deliberately makes the group unresolved in variant 4.
rclcpp::CallbackGroup::SharedPtr choose_group();

int main(int argc, char** argv) {
    rclcpp::init(argc,argv);
    auto node=std::make_shared<rclcpp::Node>("baseline");
#if VARIANT == 5
    rclcpp::TimerBase::SharedPtr keep[2];
    for (int i=0;i<2;++i) {
        auto loop_group=node->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);
        keep[i]=node->create_wall_timer(std::chrono::milliseconds(20), &first, loop_group);
    }
#endif
    auto a=node->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);
    auto b=node->create_callback_group(rclcpp::CallbackGroupType::Reentrant);
    auto t=node->create_wall_timer(std::chrono::milliseconds(20), &first, a);
#if VARIANT == 1
    auto u=node->create_wall_timer(std::chrono::milliseconds(30), &second, a);
#elif VARIANT == 4
    auto u=node->create_wall_timer(std::chrono::milliseconds(30), &second, choose_group());
#else
    auto u=node->create_wall_timer(std::chrono::milliseconds(30), &second, b);
#endif
#if VARIANT == 3
    rclcpp::executors::SingleThreadedExecutor executor;
#else
    rclcpp::executors::MultiThreadedExecutor executor(rclcpp::ExecutorOptions(), VARIANT==2 ? 1 : 2);
#endif
    executor.add_node(node);
    executor.spin();
}
