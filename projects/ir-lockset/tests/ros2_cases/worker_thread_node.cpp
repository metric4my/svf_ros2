#include <chrono>
#include <functional>
#include <memory>
#include <mutex>
#include <thread>

#include "rclcpp/rclcpp.hpp"

class WorkerThreadNode : public rclcpp::Node {
public:
  WorkerThreadNode() : Node("worker_thread_node") {
    timer_ = this->create_wall_timer(
        std::chrono::milliseconds(50),
        std::bind(&WorkerThreadNode::on_timer, this));
  }

  void start_worker() {
    worker_ = std::thread([this]() { this->worker_loop(); });
  }

  void stop_worker() {
    if (worker_.joinable()) {
      worker_.join();
    }
  }

private:
  void on_timer() {
    std::unique_lock<std::mutex> lk(mtx_);
    target_cmd_ += 1.0;  // [SAFE: write while unique_lock held]
    lk.unlock();
    is_active_ = true;   // [RACE: write after early unlock()]
  }

  void worker_loop() {
    for (int i = 0; i < 4; ++i) {
      std::unique_lock<std::mutex> lk(mtx_);
      double cmd = target_cmd_;  // [SAFE: read while unique_lock held]
      lk.unlock();
      bool active = is_active_;  // [RACE: read after early unlock()]
      (void)cmd;
      (void)active;
    }
  }

  rclcpp::TimerBase::SharedPtr timer_;
  std::thread worker_;

  std::mutex mtx_;
  double target_cmd_{0.0};
  bool is_active_{false};
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<WorkerThreadNode>();
  node->start_worker();
  rclcpp::spin(node);
  node->stop_worker();
  rclcpp::shutdown();
  return 0;
}
