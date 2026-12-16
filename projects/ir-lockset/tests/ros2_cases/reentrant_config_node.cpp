#include <chrono>
#include <functional>
#include <memory>
#include <mutex>
#include <shared_mutex>

#include "rclcpp/rclcpp.hpp"
#include "std_srvs/srv/set_bool.hpp"

class ReentrantConfigNode : public rclcpp::Node {
public:
  ReentrantConfigNode() : Node("reentrant_config_node") {
    reentrant_group_ = this->create_callback_group(rclcpp::CallbackGroupType::Reentrant);

    srv_ = this->create_service<std_srvs::srv::SetBool>(
        "/set_config",
        std::bind(&ReentrantConfigNode::on_set_config, this,
                  std::placeholders::_1, std::placeholders::_2),
        rclcpp::ServicesQoS(),
        reentrant_group_);

    timer_ = this->create_wall_timer(
        std::chrono::milliseconds(50),
        std::bind(&ReentrantConfigNode::on_timer, this),
        reentrant_group_);
  }

private:
  void on_set_config(
      const std::shared_ptr<std_srvs::srv::SetBool::Request> req,
      std::shared_ptr<std_srvs::srv::SetBool::Response> res) {
    {
      std::unique_lock<std::shared_mutex> wlk(rw_mtx_);
      gain_ = req->data ? 2.0 : 1.0;  // [SAFE: exclusive write]
    }
    {
      std::shared_lock<std::shared_mutex> rlk(rw_mtx_);
      mode_ = req->data ? 1 : 0;      // [RACE: bug - write under shared_lock]
    }
    res->success = true;
  }

  void on_timer() {
    double g = 0.0;
    {
      std::shared_lock<std::shared_mutex> rlk(rw_mtx_);
      g = gain_;  // [SAFE: shared read vs exclusive write]
    }
    int m = 0;
    {
      std::shared_lock<std::shared_mutex> rlk(rw_mtx_);
      m = mode_;  // [RACE: shared read vs shared write]
    }
    (void)g;
    (void)m;
  }

  rclcpp::CallbackGroup::SharedPtr reentrant_group_;
  rclcpp::Service<std_srvs::srv::SetBool>::SharedPtr srv_;
  rclcpp::TimerBase::SharedPtr timer_;

  std::shared_mutex rw_mtx_;
  double gain_{1.0};
  int mode_{0};
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<ReentrantConfigNode>();
  rclcpp::executors::MultiThreadedExecutor executor(rclcpp::ExecutorOptions(), 2);
  executor.add_node(node);
  executor.spin();
  rclcpp::shutdown();
  return 0;
}
