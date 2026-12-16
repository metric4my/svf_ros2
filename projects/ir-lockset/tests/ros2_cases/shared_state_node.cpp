#include <chrono>
#include <functional>
#include <memory>
#include <mutex>
#include <string>

#include "rclcpp/rclcpp.hpp"

struct SharedTelemetry {
  int seq{0};
};

SharedTelemetry g_telemetry;

class SharedStateNode : public rclcpp::Node {
public:
  explicit SharedStateNode(const std::string & name) : Node(name) {
    group_w_ = this->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);
    group_r_ = this->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);

    writer_timer_ = this->create_wall_timer(
        std::chrono::milliseconds(50),
        std::bind(&SharedStateNode::on_writer_timer, this),
        group_w_);

    reader_timer_ = this->create_wall_timer(
        std::chrono::milliseconds(50),
        std::bind(&SharedStateNode::on_reader_timer, this),
        group_r_);
  }

private:
  void on_writer_timer() {
    std::lock_guard<std::mutex> lk(mtx_);
    local_counter_ += 1;   // [SAFE: direct this field under this->mtx_]
    g_telemetry.seq += 1;  // [RACE: external global under per-node mtx_]
  }

  void on_reader_timer() {
    std::lock_guard<std::mutex> lk(mtx_);
    int local_val = local_counter_;    // [SAFE: direct this field under this->mtx_]
    int global_val = g_telemetry.seq;  // [RACE: external global under per-node mtx_]
    (void)local_val;
    (void)global_val;
  }

  rclcpp::CallbackGroup::SharedPtr group_w_;
  rclcpp::CallbackGroup::SharedPtr group_r_;
  rclcpp::TimerBase::SharedPtr writer_timer_;
  rclcpp::TimerBase::SharedPtr reader_timer_;

  std::mutex mtx_;
  int local_counter_{0};
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node_a = std::make_shared<SharedStateNode>("node_a");
  auto node_b = std::make_shared<SharedStateNode>("node_b");
  rclcpp::executors::MultiThreadedExecutor executor(rclcpp::ExecutorOptions(), 2);
  executor.add_node(node_a);
  executor.add_node(node_b);
  executor.spin();
  rclcpp::shutdown();
  return 0;
}
