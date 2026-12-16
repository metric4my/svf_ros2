// All cross-tool identities come from persistent metadata. Local numbering is
// used only for CFG blocks and stack slots within this run.
#include "SVF-LLVM/SVFIRBuilder.h"
#include "WPA/Andersen.h"
#include "Util/CommandLine.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/ADT/SCCIterator.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/Demangle/Demangle.h"
#include "llvm/Support/JSON.h"
#include <map>
#include <set>
using namespace llvm;
namespace J = llvm::json;
using Obj=J::Object;
using Arr=J::Array;

static StringRef key(const Instruction &i) {
    auto *md=i.getMetadata("ros2.inst_key");
    return md ? cast<MDString>(md->getOperand(0))->getString() : StringRef();
}
static const Function *target(const CallBase &c) {
    return dyn_cast<Function>(c.getCalledOperand()->stripPointerCastsAndAliases());
}
static std::string typeName(Type *t) {
    auto *s=dyn_cast<StructType>(t);
    if(!s || !s->hasName()) return {};
    auto n=s->getName();
    if(!n.consume_front("class.")) n.consume_front("struct.");
    return n.str();
}

// Only a single nonescaping spill of the receiver may be looked through.
// Dereferencing a member pointer must never produce a direct-field proof.
static Value *unspill(Value *p) {
    auto *l=dyn_cast<LoadInst>(p);
    if(!l) return p;
    auto *a=dyn_cast<AllocaInst>(l->getPointerOperand());
    if(!a || !a->getAllocatedType()->isPointerTy()) return p;
    StoreInst *write=nullptr;
    for(auto *u:a->users()) {
        if(isa<LoadInst,DbgInfoIntrinsic>(u)) continue;
        auto *s=dyn_cast<StoreInst>(u);
        if(!s || write || s->getPointerOperand()!=a || s->getValueOperand()==a) return p;
        write=s;
    }
    // Only the ordinary -O0 entry spill. A unique store elsewhere may
    // execute after the load or belong to another loop iteration.
    if(!write || !a->isStaticAlloca() ||
       write->getParent()!=&l->getFunction()->getEntryBlock() ||
       (l->getParent()==write->getParent() && !write->comesBefore(l))) return p;
    return write->getValueOperand();
}

static bool objectMethod(const Function &f) {
    auto *sp=f.getSubprogram();
    if(!sp || !sp->getType() || f.arg_empty() || !f.getArg(0)->getType()->isPointerTy()
       || f.hasParamAttribute(0,Attribute::StructRet)) return false;
    auto types=sp->getType()->getTypeArray();
    return types.size()>1 && types[1] && types[1]->isObjectPointer();
}

static Value *accessPtr(Instruction &i) {
    if(auto *rmw=dyn_cast<AtomicRMWInst>(&i)) return rmw->getPointerOperand();
    if(auto *cx=dyn_cast<AtomicCmpXchgInst>(&i)) return cx->getPointerOperand();
    return getLoadStorePointerOperand(&i);
}

struct Exporter {
    SVF::LLVMModuleSet &mods;
    SVF::SVFIR &pag;
    SVF::AndersenWaveDiff &pta;
    std::map<Value*,int> slots;
    std::map<const Function*,std::string> names;
    Obj singletons;
    std::map<const AllocaInst*,std::pair<int,const CallBase*>> constructors;
    // A PTA singleton alone cannot prove that all dynamic receivers are
    // represented. Require an actual registration-to-main SSA chain too.
    Arr routes(Module &m) {
        Arr result;
        auto *main=m.getFunction("main");
        if(!main || main->isDeclaration() || constructors.empty()) return result;
        DominatorTree dt(*main);
        for(auto &f:m) for(auto &i:instructions(f)) {
            auto *md=i.getMetadata("ros2_stub_call");
            auto *stub=dyn_cast<CallBase>(&i);
            if(!md || !md->getNumOperands() || !stub || stub->arg_empty()) continue;
            auto *event=dyn_cast<MDString>(md->getOperand(0));
            auto *callee=target(*stub);
            if(!event || !callee || !objectMethod(*callee)) continue;
            auto *v=unspill(stub->getArgOperand(0));
            const CallBase *launch=stub;
            if(&f!=main) {
                if(!objectMethod(f) || v!=f.getArg(0) || !f.hasOneUse()) continue;
                launch=dyn_cast<CallBase>(*f.user_begin());
                if(!launch || launch->arg_empty() || target(*launch)!=&f ||
                   launch->getFunction()!=main || launch->getMetadata("ros2_stub_call")) continue;
                v=unspill(launch->getArgOperand(0));
            }
            auto *a=dyn_cast<AllocaInst>(v);
            auto it=constructors.find(a);
            if(!a || it==constructors.end() || !dt.dominates(it->second.second,launch)) continue;
            result.push_back(Obj{{"event",event->getString()},{"target",callee->getName()},
                                 {"slot",std::to_string(it->second.first)},{"launch",key(*launch)}});
        }
        return result;
    }
    const std::string &name(const Function *f) {
        auto &s=names[f];
        if(s.empty()) s=demangle(f->getName().str());
        return s;
    }
    Obj points(Value *v) {
        Obj r;
        Arr objs,bases,kinds;
        std::set<unsigned> seen;
        bool has=mods.hasValueNode(v);
        if(has) for(auto id:pta.getPts(mods.getValueNode(v))) {
            objs.push_back((int64_t)id);
            auto base=pag.getBaseObjVar(id);
            if(!seen.insert(base).second) continue;
            bases.push_back((int64_t)base);
            auto *b=pag.getBaseObject(id);
            kinds.push_back(pag.isBlkObj(base)?"unknown":b->isHeap()?"heap":
                            b->isStack()?"stack":b->isGlobalObj()?"global":"other");
        }
        r["status"]=!has?"no_node":objs.empty()?"empty":"resolved";
        r["objects"]=std::move(objs); r["bases"]=std::move(bases);
        r["base_kinds"]=std::move(kinds);
        return r;
    }
    Obj address(Value *v,Function &f,bool withPts) {
        Obj r{{"origin","other"}};
        if(!v->getType()->isPointerTy()) return r;
        if(withPts) r["pts"]=points(v);
        int64_t off=0;
        auto *b=GetPointerBaseWithConstantOffset(v,off,f.getParent()->getDataLayout());
        auto *base=unspill(b);
        r["offset"]=off;
        if(auto *g=dyn_cast<GlobalVariable>(base)) {
            if(!g->isThreadLocal() && !g->isInterposable()) {
                r["origin"]="global"; r["name"]=g->getName();
            }
        } else if(auto *a=dyn_cast<AllocaInst>(base)) {
            r["origin"]="stack"; r["slot"]=slots.at(a);
        } else if(auto *arg=dyn_cast<Argument>(base)) {
            r["arg"]=arg->getArgNo();
            auto *gep=dyn_cast<GetElementPtrInst>(v);
            if(arg==f.getArg(0) && objectMethod(f) && gep && gep->getPointerOperand()==b &&
               gep->getNumIndices()==2 && isa<ConstantInt>(gep->getOperand(1)) &&
               cast<ConstantInt>(gep->getOperand(1))->isZero() && isa<ConstantInt>(gep->getOperand(2))) {
                auto cls=typeName(gep->getSourceElementType());
                if(!cls.empty() && StringRef(name(&f)).starts_with(cls+"::")) {
                    r["receiver_arg"]=0; r["origin"]="this"; r["class"]=cls;
                    r["field"]=cast<ConstantInt>(gep->getOperand(2))->getZExtValue();
                    if(withPts) r["extent"]=f.getParent()->getDataLayout().getTypeAllocSize(
                        gep->getResultElementType()).getKnownMinValue();
                }
            }
        }
        return r;
    }
    // Recognize outer standard wrappers only. Never descend through a summary.
    void event(CallBase &c,const Function &fn,Obj &o) {
        if(c.arg_empty()) return;
        StringRef n=name(&fn);
        auto addr=[&](unsigned k){return address(c.getArgOperand(k),*c.getFunction(),true);};
        Obj e{{"mode","exclusive"}};
        Arr locks;
        if(n=="pthread_mutex_lock" || n=="pthread_mutex_trylock" || n=="pthread_mutex_unlock") {
            e["op"]=n.ends_with("unlock")?"unlock":"try";
            e["zero_success"]=true;
            locks.push_back(addr(0));
        } else {
            if(!n.starts_with("std::")) return;
            auto scope=n.split('(').first.rsplit("::");
            StringRef cls=scope.first, meth=scope.second;
            auto type=cls.split('<').first;
            bool guard=type=="std::lock_guard" || type=="std::unique_lock" ||
                       type=="std::scoped_lock" || type=="std::shared_lock";
            if(!guard && cls!="std::mutex" && cls!="std::shared_mutex") return;
            if(type=="std::shared_lock" || meth.ends_with("_shared")) e["mode"]="shared";
            if(guard) {
                e["guard"]=addr(0);
                // Reject user-defined BasicLockable implementations and timed/move overloads.
                StringRef types=cls.split('<').second;
                if(!types.consume_back(">")) return;
                while(!types.empty()) {
                    auto pair=types.split(',');
                    if(pair.first.trim()!="std::mutex" && pair.first.trim()!="std::shared_mutex") {
                        e["op"]="unknown"; o["event"]=std::move(e); return;
                    }
                    types=pair.second;
                }
            }
            if(guard && meth==type.rsplit("::").second) {
                e["op"]=n.contains("defer_lock_t")?"defer":n.contains("try_to_lock_t")?"try":
                        n.contains("adopt_lock_t")?"adopt":"lock";
                e["construct"]=true;
                if(n.contains("&&") || c.arg_size()<2 || n.contains("chrono::")) e["op"]="unknown";
                else for(unsigned k=1;k<c.arg_size();k++)
                    if(c.getArgOperand(k)->getType()->isPointerTy()) locks.push_back(addr(k));
            } else {
                if(!guard) locks.push_back(addr(0));
                if(meth.starts_with("~")) e["op"]="destroy";
                else if(meth=="unlock" || meth=="unlock_shared") e["op"]="unlock";
                else if(meth=="lock" || meth=="lock_shared") e["op"]="lock";
                else if(meth=="try_lock" || meth=="try_lock_shared") e["op"]="try";
                else if(meth=="owns_lock" || meth=="operator bool") e["op"]="owns";
                else if(meth=="release") e["op"]="detach";
                else if(meth=="swap" || meth=="operator=") e["op"]="transfer";
                else e["op"]="unknown";
            }
        }
        e["locks"]=std::move(locks);
        o["event"]=std::move(e);
    }
    void branch(BranchInst &br, Obj &block) {
        if(!br.isConditional()) return;
        Value *v=br.getCondition();
        bool nonzero=true;
        if(auto *cmp=dyn_cast<ICmpInst>(v)) {
            auto *k=dyn_cast<ConstantInt>(cmp->getOperand(1));
            if(!k || !k->isZero() || !cmp->isEquality()) return;
            nonzero=cmp->getPredicate()==CmpInst::ICMP_NE;
            v=cmp->getOperand(0);
        }
        if(auto *c=dyn_cast<CallBase>(v)) {
            block["test"]=key(*c);
            block["nonzero"]=nonzero;
        }
    }
    // Exact -O0 argument spills are SSA copies, not loads through user pointers.
    static bool sameReceiver(Function &f, const CallBase &c, const Function &g) {
        return objectMethod(f) && objectMethod(g) && !c.arg_empty() &&
               unspill(c.getArgOperand(0)->stripPointerCasts())==f.getArg(0);
    }

    // A closed automatic object is inaccessible to opaque code, even on
    // re-entry. Reject every use not accounted for, including storing the
    // address in a closure, returning it, or passing it to an opaque call.
    bool confined(Value *v, unsigned depth=0, const CallBase *launch=nullptr) {
        if(depth>=32) return false;
        for(auto &use:v->uses()) {
            auto *u=use.getUser();
            if(isa<DbgInfoIntrinsic>(u)) continue;
            if(auto *l=dyn_cast<LoadInst>(u); l && !launch && !l->getType()->isPointerTy()) continue;
            if(auto *w=dyn_cast<StoreInst>(u)) {
                if(w->getPointerOperand()==v && w->getValueOperand()!=v) continue;
                auto *a=dyn_cast<AllocaInst>(w->getPointerOperand());
                if(!a || !a->isStaticAlloca()) return false;
                for(auto *user:a->users()) {
                    if(user==w || isa<DbgInfoIntrinsic>(user)) continue;
                    auto *l=dyn_cast<LoadInst>(user);
                    if(!l || unspill(l)!=v || !confined(l,depth+1,launch)) return false;
                }
                continue;
            }
            if(isa<GetElementPtrInst,BitCastInst>(u)) {
                if(!confined(u,depth+1,launch)) return false;
                continue;
            }
            auto *call=dyn_cast<CallBase>(u);
            if(!call || !call->isArgOperand(&use)) return false;
            auto *g=target(*call);
            if(!g || call->getMetadata("ros2_stub_call")) return false;
            if(launch) {
                // Check uses in the allocating function, including initialization.
                unsigned k=call->getArgOperandNo(&use);
                if(k==0 && (call==launch || isa<MemSetInst>(call))) continue;
                if(g->isDeclaration() || g->isInterposable() || k>=g->arg_size() ||
                   !confined(g->getArg(k),depth+1,launch)) return false;
                continue;
            }
            if(g->isIntrinsic()) return false;
            Obj op;
            event(*call,*g,op);
            auto *e=op.getObject("event");
            if(!e) return false;
            auto kind=e->getString("op").value_or("");
            if(kind!="lock" && kind!="destroy" && kind!="unlock") return false;
            if(auto *guard=e->getObject("guard"); guard && call->getArgOperand(0)!=v) {
                auto *a=dyn_cast<AllocaInst>(call->getArgOperand(0));
                if(!a || !confined(a,depth+1)) return false;
            }
        }
        return true;
    }
    bool closedReceiver(Function &f) {
        if(!objectMethod(f) || !f.hasLocalLinkage() || f.use_empty()) return false;
        for(auto *user:f.users()) {
            auto *call=dyn_cast<CallBase>(user);
            if(!call || target(*call)!=&f || call->arg_empty() ||
               call->getMetadata("ros2_stub_call")) return false;
            auto *a=dyn_cast<AllocaInst>(call->getArgOperand(0));
            if(!a || !a->isStaticAlloca() || !confined(a,0,call)) return false;
        }
        return confined(f.getArg(0));
    }

    // Describe writes by storage, never by the spelling of a library API.
    Obj destination(Function &f,Value *ptr,uint64_t width) {
        auto &dl=f.getParent()->getDataLayout();
        int64_t off=0;
        auto *root=unspill(GetPointerBaseWithConstantOffset(ptr,off,dl));
        if(auto *a=dyn_cast<AllocaInst>(root); a && a->isStaticAlloca() && off>=0) {
            auto bytes=a->getAllocationSize(dl);
            if(bytes && !bytes->isScalable() && uint64_t(off)<=bytes->getFixedValue() &&
               width<=bytes->getFixedValue()-off)
                return Obj{{"slot",slots.at(a)}};
        }
        if(isa<Argument>(root) && off>=0 && width<=uint64_t(INT64_MAX-off)) {
            Obj result{{"offset",off},{"width",int64_t(width)}};
            // A forwarded sret formal is bounded in the caller's context.
            if(root==f.getArg(0)) result["arg0_end"]=off+int64_t(width);
            auto *top=dyn_cast<GetElementPtrInst>(ptr);
            while(top && isa<GetElementPtrInst>(top->getPointerOperand()))
                top=cast<GetElementPtrInst>(top->getPointerOperand());
            if(top && objectMethod(f)) {
                auto cls=typeName(top->getSourceElementType());
                if(!cls.empty() && StringRef(name(&f)).starts_with(cls+"::"))
                    result["class"]=cls;
            }
            if(!result.get("class")) result["unknown"]=true;
            return result;
        }
        if(auto *g=dyn_cast<GlobalVariable>(root); g && !g->isInterposable())
            return Obj{{"global",g->getName()},{"scalar",g->getValueType()->isIntegerTy() || g->getValueType()->isFloatingPointTy()}};
        return Obj{{"unknown",true}};
    }
    static bool inertIntrinsic(CallBase &c) {
        switch(c.getIntrinsicID()) {
        case Intrinsic::dbg_declare: case Intrinsic::dbg_value: case Intrinsic::dbg_assign:
        case Intrinsic::dbg_label: case Intrinsic::lifetime_start: case Intrinsic::lifetime_end:
            return true;
        default:
            return c.doesNotAccessMemory() && c.hasFnAttr(Attribute::Speculatable) &&
                   c.hasFnAttr(Attribute::NoSync) && c.willReturn() && c.doesNotThrow();
        }
    }
    Obj function(Function &f) {
        slots.clear();
        std::map<BasicBlock*,int> ids;
        for(auto &b:f) ids[&b]=ids.size();
        for(auto &i:instructions(f)) if(isa<AllocaInst>(i)) slots[&i]=slots.size();
        std::set<BasicBlock*> cyclic;
        if(f.getName()=="main")
            for(auto it=scc_begin(&f);!it.isAtEnd();++it)
                if(it.hasCycle()) cyclic.insert(it->begin(),it->end());
        Obj out{{"local_no_may_unlock",!f.isInterposable() && !f.hasAvailableExternallyLinkage() && !f.isVarArg()}};
        if(closedReceiver(f)) out["closed_receiver"]=true;
        auto &dl=f.getParent()->getDataLayout();
        Arr blocks;
        bool receiver=false;
        for(auto &b:f) {
            Obj block{{"exit",b.getTerminator()->getOpcodeName()},{"landingpad",b.isLandingPad()}};
            Arr ops,succ;
            unsigned order=0;
            for(auto &i:b) {
                auto idx=order++;
                auto k=key(i);
                auto *c=dyn_cast<CallBase>(&i);
                if(k.empty() && !c && !i.mayWriteToMemory()) continue;
                if(k.empty() && c && isa<DbgInfoIntrinsic>(c)) continue;
                Obj op{{"key",k},{"order",idx},{"kind",i.getOpcodeName()}};
                if(auto *w=dyn_cast<StoreInst>(&i)) {
                    auto bytes=dl.getTypeStoreSize(w->getValueOperand()->getType());
                    auto dest=destination(f,w->getPointerOperand(),bytes.getKnownMinValue());
                    if(bytes.isScalable()) dest=Obj{{"unknown",true}};
                    if(!dest.getInteger("slot") &&
                       (w->getValueOperand()->getType()->isPointerTy() ||
                        w->getValueOperand()->getType()->isAggregateType()))
                        op["publish"]=true;
                    op["write"]=std::move(dest);
                } else if(!c && i.mayWriteToMemory()) op["barrier"]=true;
                if(c) {
                    auto *fn=target(*c);
                    if(fn && !c->arg_empty() && c->getArgOperand(0)->getType()->isPointerTy()) {
                        auto *arg=unspill(c->getArgOperand(0));
                        if(auto *a=dyn_cast<AllocaInst>(arg); a && a->isStaticAlloca() &&
                           c->paramHasAttr(0,Attribute::StructRet)) {
                            auto size=a->getAllocationSize(dl);
                            if(size && !size->isScalable()) {
                                op["return_slot"]=slots.at(a);
                                op["return_size"]=size->getFixedValue();
                            }
                        } else if(!f.arg_empty() && arg==f.getArg(0)) op["forward_arg0"]=true;
                    }
                    if(fn && sameReceiver(f,*c,*fn)) op["same_receiver"]=true;
                    if(c->isInlineAsm()) op["barrier"]=true;
                    if(fn && fn->isIntrinsic()) {
                        op["intrinsic"]=true;
                        if(auto *m=dyn_cast<AnyMemIntrinsic>(c)) {
                            auto *n=dyn_cast<ConstantInt>(m->getLength());
                            if(n && n->getValue().getActiveBits()<63)
                                op["write"]=destination(f,m->getRawDest(),n->getZExtValue());
                            else op["barrier"]=true;
                        } else if(!inertIntrinsic(*c)) op["barrier"]=true;
                    }
                    op["call"]=fn?fn->getName():StringRef();
                    op["stub"]=bool(c->getMetadata("ros2_stub_call"));
                    op["pure"]=c->onlyReadsMemory();
                    if(!fn && mods.hasValueNode(&f)) {
                        SVF::CallGraph::FunctionSet ts;
                        pta.getCallGraph()->getCallees(mods.getCallICFGNode(c),ts);
                        Arr targets;
                        for(auto *t:ts) targets.push_back(t->getName());
                        op["targets"]=std::move(targets);
                    }
                    if(fn && !fn->isIntrinsic()) event(*c,*fn,op);
                    if(op.getObject("event")) receiver=true;
                    if(fn && f.getName()=="main" && c->arg_size()) {
                        auto *a=dyn_cast<AllocaInst>(c->getArgOperand(0));
                        auto cls=a?typeName(a->getAllocatedType()):"";
                        if(a && a->isStaticAlloca() && !a->isArrayAllocation() && !cls.empty() &&
                           StringRef(name(fn)).starts_with(cls+"::"+cls.substr(cls.rfind(":")+1)+"(")) {
                            auto slot=std::to_string(slots.at(a));
                            bool once=!cyclic.count(&b) && !singletons.get(slot);
                            constructors[a]={slots.at(a),c};
                            singletons[slot]=Obj{{"class",cls},{"once",once},{"ctor",k},{"pts",points(a)}};
                        }
                    }
                } else if(auto *p=accessPtr(i)) {
                    auto a=address(p,f,false);
                    if(a.getString("origin")=="this") receiver=true;
                    if(a.getString("origin")!="other") op["address"]=std::move(a);
                }
                ops.push_back(std::move(op));
            }
            if(auto *br=dyn_cast<BranchInst>(b.getTerminator())) branch(*br,block);
            for(auto *s:successors(&b)) succ.push_back(ids.at(s));
            if(auto *inv=dyn_cast<InvokeInst>(b.getTerminator())) {
                block["normal"]=ids.at(inv->getNormalDest());
                block["unwind"]=ids.at(inv->getUnwindDest());
            }
            block["succ"]=std::move(succ); block["ops"]=std::move(ops);
            blocks.push_back(std::move(block));
        }
        if(receiver && f.arg_size() && f.getArg(0)->getType()->isPointerTy())
            out["receiver"]=points(f.getArg(0));
        out["blocks"]=std::move(blocks);
        return out;
    }
};

int main(int argc,char **argv) {
    if(!getenv("LOCK_FACTS") || !getenv("LOCK_SHA256")) return 2;
    auto files=OptionBase::parseOptions(argc,argv,"Lock facts","instrumented.bc");
    SVF::LLVMModuleSet::buildSVFModule(files);
    auto *mods=SVF::LLVMModuleSet::getLLVMModuleSet();
    SVF::SVFIRBuilder builder;
    auto *pag=builder.build();
    auto *pta=SVF::AndersenWaveDiff::createAndersenWaveDiff(pag);
    Exporter x{*mods,*pag,*pta};
    std::error_code ec;
    raw_fd_ostream out(getenv("LOCK_FACTS"),ec);
    if(ec) return 1;
    J::OStream stream(out);
    bool found=false;
    stream.object([&]{
        stream.attribute("instrumented_sha256",getenv("LOCK_SHA256"));
        stream.attributeObject("functions",[&]{
            for(Module &m:mods->getLLVMModules()) if(m.getNamedMetadata("ros2.stub.module")) {
                found=true;
                for(auto &f:m) if(!f.isDeclaration()) stream.attribute(f.getName(),x.function(f));
            }
        });
        for(Module &m:mods->getLLVMModules())
            if(m.getNamedMetadata("ros2.stub.module")) stream.attribute("routes",x.routes(m));
        stream.attribute("stack",std::move(x.singletons));
    });
    out.flush();
    return !found || out.has_error();
}
