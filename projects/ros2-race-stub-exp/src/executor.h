#include "llvm/Demangle/Demangle.h"
#include "llvm/Support/MemoryBuffer.h"

struct VirtualAPI { std::string method,kind; int64_t lo,hi; };
static std::map<uint64_t,VirtualAPI> methods;
static bool readProbe(const char *path) {
    if(!path) return false;
    auto buf=MemoryBuffer::getFile(path);
    if(!buf) return false;
    auto parsed=j::parse((*buf)->getBuffer());
    if(!parsed){ consumeError(parsed.takeError()); return false; }
    if(!parsed->getAsArray()) return false;
    for(auto &v:*parsed->getAsArray()){
        auto *o=v.getAsObject();
        if(!o) return false;
        auto k=o->getInteger("slot"),lo=o->getInteger("min_args"),hi=o->getInteger("max_args");
        auto m=o->getString("method"),t=o->getString("kind");
        if(!k||!lo||!hi||!m||!t||*k<0||*lo<1||*hi<*lo||
           !methods.emplace(*k,VirtualAPI{m->str(),t->str(),*lo,*hi}).second) return false;
    }
    return methods.size()==10;
}

static Value *ssaCopy(Value *v) {
    for(int i=0;i<6;i++){
        v=v->stripPointerCasts();
        auto *l=dyn_cast<LoadInst>(v);
        auto *a=l?dyn_cast<AllocaInst>(l->getPointerOperand()):nullptr;
        if(!a||!a->isStaticAlloca()||!a->getAllocatedType()->isPointerTy()) break;
        StoreInst *write=nullptr;
        for(auto *u:a->users()){
            if(isa<LoadInst,DbgInfoIntrinsic>(u)) continue;
            auto *s=dyn_cast<StoreInst>(u);
            if(!s||write||s->getPointerOperand()!=a||s->getValueOperand()==a) return v;
            write=s;
        }
        if(!write||write->getParent()!=&l->getFunction()->getEntryBlock()||
           (l->getParent()==write->getParent()&&!write->comesBefore(l))) break;
        v=write->getValueOperand();
    }
    return v;
}

static bool executorType(StringRef type) {
    return type=="rclcpp::Executor" || type=="rclcpp::executors::SingleThreadedExecutor" ||
        type=="rclcpp::executors::MultiThreadedExecutor" ||
        type=="rclcpp::executors::StaticSingleThreadedExecutor";
}
static bool executorConstructor(StringRef n) {
    if(!n.consume_front("_ZN6rclcpp9executors")) return false;
    if(!(n.consume_front("22SingleThreadedExecutor") ||
         n.consume_front("21MultiThreadedExecutor") ||
         n.consume_front("28StaticSingleThreadedExecutor"))) return false;
    return n.starts_with("C1E") || n.starts_with("C2E");
}
static bool executorReceiver(Value *v) {
    if(auto *a=dyn_cast<AllocaInst>(v)){
        auto *t=dyn_cast<StructType>(a->getAllocatedType());
        return t && t->hasName() && executorType(t->getName().drop_front(6));
    }
    if(auto *arg=dyn_cast<Argument>(v)){
        auto *sp=arg->getParent()->getSubprogram();
        if(!sp||!sp->getType()||arg->getParent()->hasStructRetAttr()) return false;
        auto types=sp->getType()->getTypeArray();
        unsigned i=arg->getArgNo()+1;
        if(types.size()!=arg->getParent()->arg_size()+1 || i>=types.size()) return false;
        auto *p=dyn_cast_or_null<DIDerivedType>(types[i]);
        if(!p||(p->getTag()!=dwarf::DW_TAG_pointer_type && p->getTag()!=dwarf::DW_TAG_reference_type)) return false;
        auto *t=dyn_cast_or_null<DICompositeType>(p->getBaseType());
        if(!t) return false;
        if(t->getIdentifier().empty()){
            std::string qualified=t->getName().str();
            for(auto *scope=t->getScope();scope;scope=scope->getScope()){
                if(!isa<DINamespace>(scope)) return false;
                qualified=scope->getName().str()+"::"+qualified;
            }
            return executorType(qualified);
        }
        if(!t->getIdentifier().starts_with("_ZTS")) return false;
        std::string name=demangle(t->getIdentifier().str());
        StringRef n=name;
        return n.consume_front("typeinfo name for ") && executorType(n);
    }
    auto *c=dyn_cast<CallBase>(v);
    auto *fn=c?directTarget(*c):nullptr;
    if(!fn||c->arg_size()!=1) return false;
    auto name=demangle(fn->getName().str());
    StringRef n=name;
    if(!(n.consume_front("std::__shared_ptr_access<")||n.consume_front("std::__shared_ptr<")||
         n.consume_front("std::shared_ptr<")||n.consume_front("std::unique_ptr<"))) return false;
    return executorType(n.take_until([](char ch){return ch==','||ch=='>';})) &&
        (n.ends_with(">::operator->() const")||n.ends_with(">::get() const"));
}

static std::optional<uint64_t> virtualSlot(CallBase &c) {
    if(c.arg_empty()||!c.getArgOperand(0)->getType()->isPointerTy()||!c.getType()->isVoidTy()) return {};
    auto *fn=dyn_cast<LoadInst>(c.getCalledOperand());
    if(!fn||!fn->isSimple()) return {};
    Value *p=fn->getPointerOperand();
    uint64_t slot=0;
    if(auto *g=dyn_cast<GetElementPtrInst>(p)){
        if(!g->getSourceElementType()->isPointerTy()||g->getNumIndices()!=1) return {};
        auto *k=dyn_cast<ConstantInt>(g->getOperand(1));
        if(!k||k->isNegative()||k->getBitWidth()>64) return {};
        slot=k->getZExtValue();
        p=g->getPointerOperand();
    }
    auto *table=dyn_cast<LoadInst>(p);
    if(!table||!table->isSimple()) return {};
    auto *recv=ssaCopy(c.getArgOperand(0));
    if(ssaCopy(table->getPointerOperand())!=recv||!executorReceiver(recv)) return {};
    auto it=methods.find(slot);
    if(it==methods.end()||c.arg_size()<it->second.lo||c.arg_size()>it->second.hi) return {};
    return slot;
}
