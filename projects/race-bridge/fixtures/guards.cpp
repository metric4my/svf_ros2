#include <rclcpp/rclcpp.hpp>
#include <mutex>
#include <shared_mutex>
int global_data;
std::mutex global_lock;
int safe_global;
class GuardNode : public rclcpp::Node {
  std::mutex mtx_, other_;
  std::shared_mutex rw_;
  int safe_ = 0, unsafe_ = 0, shared_ = 0;
  rclcpp::TimerBase::SharedPtr timer_;
public:
  explicit GuardNode(const char *name) : Node(name) {}
  void start_left() {
    timer_ = create_wall_timer(std::chrono::milliseconds(10), std::bind(&GuardNode::left, this));
  }
  void start_right() {
    timer_ = create_wall_timer(std::chrono::milliseconds(10), std::bind(&GuardNode::right, this));
  }
  void left() {
    {
      std::lock_guard<std::mutex> guard(mtx_);
      ++safe_;
      ++global_data;
      ++unsafe_;
    }
    {
      std::shared_lock<std::shared_mutex> read(rw_);
      ++shared_;
    }
    std::lock_guard<std::mutex> global(global_lock);
    ++safe_global;
  }
  void right() {
    {
      std::lock_guard<std::mutex> guard(mtx_);
      ++safe_;
      ++global_data;
    }
    {
      std::lock_guard<std::mutex> different(other_);
      ++unsafe_;
    }
    {
      std::shared_lock<std::shared_mutex> read(rw_);
      ++shared_;
    }
    std::lock_guard<std::mutex> global(global_lock);
    ++safe_global;
  }
};
int main(int argc, char **argv) {
  rclcpp::init(argc, argv);
  auto a = std::make_shared<GuardNode>("a");
  auto b = std::make_shared<GuardNode>("b");
  a->start_left();
  b->start_right();
  rclcpp::executors::MultiThreadedExecutor exec(rclcpp::ExecutorOptions(), 2);
  exec.add_node(a);
  exec.add_node(b);
  exec.spin();
}
