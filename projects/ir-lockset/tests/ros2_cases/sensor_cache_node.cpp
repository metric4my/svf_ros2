#include <chrono>
#include <functional>
#include <memory>
#include <mutex>

#include "rclcpp/rclcpp.hpp"
#include "std_msgs/msg/float64.hpp"

class SensorCacheNode : public rclcpp::Node {
public:
  SensorCacheNode() : Node("sensor_cache_node") {
    sub_group_ = this->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);
    timer_group_ = this->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);

    rclcpp::SubscriptionOptions sub_opts;
    sub_opts.callback_group = sub_group_;

    sub_ = this->create_subscription<std_msgs::msg::Float64>(
        "/speed", 10,
        std::bind(&SensorCacheNode::on_speed, this, std::placeholders::_1),
        sub_opts);

    timer_ = this->create_wall_timer(
        std::chrono::milliseconds(50),
        std::bind(&SensorCacheNode::on_timer, this),
        timer_group_);
  }

private:
  void on_speed(const std_msgs::msg::Float64::SharedPtr msg) {
    std::lock_guard<std::mutex> lk(mtx_);
    latest_speed_ = msg->data;  // [SAFE: write under this->mtx_]
    update_count_ += 1;         // [RACE: write under lock, read unlocked in on_timer]
  }

  void on_timer() {
    double speed_copy = 0.0;
    {
      std::lock_guard<std::mutex> lk(mtx_);
      speed_copy = latest_speed_;  // [SAFE: read under this->mtx_]
    }
    int count_copy = update_count_;  // [RACE: unlocked read]
    (void)speed_copy;
    (void)count_copy;
  }

  rclcpp::CallbackGroup::SharedPtr sub_group_;
  rclcpp::CallbackGroup::SharedPtr timer_group_;
  rclcpp::Subscription<std_msgs::msg::Float64>::SharedPtr sub_;
  rclcpp::TimerBase::SharedPtr timer_;

  std::mutex mtx_;
  double latest_speed_{0.0};
  int update_count_{0};
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<SensorCacheNode>();
  rclcpp::executors::MultiThreadedExecutor executor(rclcpp::ExecutorOptions(), 2);
  executor.add_node(node);
  executor.spin();
  rclcpp::shutdown();
  return 0;
}
