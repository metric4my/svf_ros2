#include <rclcpp/rclcpp.hpp>
using E=rclcpp::Executor;
using N=rclcpp::Node::SharedPtr;
using B=rclcpp::node_interfaces::NodeBaseInterface::SharedPtr;
using G=rclcpp::CallbackGroup::SharedPtr;
extern "C" {
void probe_spin(E &e){ e.spin(); }
void probe_single(rclcpp::executors::SingleThreadedExecutor &e){ e.spin(); }
void probe_multi(rclcpp::executors::MultiThreadedExecutor &e){ e.spin(); }
void probe_spin_some(E &e){ e.spin_some(); }
void probe_spin_once(E &e){ e.spin_once(); }
void probe_add_node(E &e,N &n){ e.add_node(n); }
void probe_add_node_base(E &e,B &n){ e.add_node(n); }
void probe_add_callback_group(E &e,G &g,B &n){ e.add_callback_group(g,n); }
void probe_cancel(E &e){ e.cancel(); }
void probe_remove_node(E &e,N &n){ e.remove_node(n); }
void probe_remove_node_base(E &e,B &n){ e.remove_node(n); }
void probe_remove_callback_group(E &e,G &g){ e.remove_callback_group(g); }
}
