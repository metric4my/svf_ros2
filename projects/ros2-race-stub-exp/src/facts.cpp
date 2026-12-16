// Extract call edges from SVF, instruction and operand facts from the same LLVM module.
#include "SVF-LLVM/SVFIRBuilder.h"
#include "WPA/Andersen.h"
#include "Util/CommandLine.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/Analysis/AliasAnalysis.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Dominators.h"
#include "llvm/ADT/SCCIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/Support/JSON.h"
#include <filesystem>
#include <cstdlib>
#include <set>
#include <map>
namespace fs = std::filesystem;
namespace j = llvm::json;
using namespace llvm;

static const Function* directTarget(const CallBase& c) {
    return dyn_cast<Function>(c.getCalledOperand()->stripPointerCastsAndAliases());
}

#include "executor.h"

// Accept only the writes emitted for the address word of a normalized PMF.
// All other uses must be bind arg 1 or isolated stores to the adjustment word.
static bool isolatedBindSlot(const AllocaInst& a) {
    const auto& dl=a.getModule()->getDataLayout();
    for(const Use& use:a.uses()) {
        auto* u=use.getUser();
        if(isa<DbgInfoIntrinsic>(u)) continue;
        if(auto* s=dyn_cast<StoreInst>(u)) {
            if(s->getPointerOperand()==&a && s->getValueOperand()->getType()->isPointerTy()
               && s->getValueOperand()!=&a) continue;
        }
        if(auto* g=dyn_cast<GetElementPtrInst>(u)) {
            int64_t off=0;
            if(GetPointerBaseWithConstantOffset(g,off,dl)!=&a || off!=8) return false;
            for(auto* v:g->users()) {
                auto* s=dyn_cast<StoreInst>(v);
                if(!s || s->getPointerOperand()!=g || !s->getValueOperand()->getType()->isIntegerTy(64)) return false;
            }
            continue;
        }
        if(auto* c=dyn_cast<CallBase>(u))
            if(auto* f=directTarget(*c))
                if(f->getName().starts_with("_ZSt4bindI") && c->isArgOperand(&use) && c->getArgOperandNo(&use)==1) continue;
        return false;
    }
    return true;
}
// Prove confinement by following the address, including Clang -O0 argument
// spills in small direct callees. A returned alias is safe only if discarded.
static bool confined(const Value *address, unsigned depth = 0, bool discarded = false) {
    if (depth > 8) return false;
    for (const Use &use : address->uses()) {
        auto *u = use.getUser();
        if (isa<DbgInfoIntrinsic>(u) || isa<IntrinsicInst>(u) && (cast<IntrinsicInst>(u)->getIntrinsicID()==Intrinsic::lifetime_start || cast<IntrinsicInst>(u)->getIntrinsicID()==Intrinsic::lifetime_end)) continue;
        if (isa<LoadInst>(u) || (discarded && isa<ReturnInst>(u))) continue;
        if (isa<GetElementPtrInst, BitCastInst>(u)) {
            if (!confined(u, depth+1, discarded)) return false;
            continue;
        }
        if (auto *store = dyn_cast<StoreInst>(u)) {
            if (use.getOperandNo() == StoreInst::getPointerOperandIndex()) continue;
            auto *slot = dyn_cast<AllocaInst>(store->getPointerOperand());
            if (!slot || !slot->getAllocatedType()->isPointerTy()) return false;
            for (auto *user : slot->users()) {
                if (user == store || isa<DbgInfoIntrinsic>(user)) continue;
                if (!isa<LoadInst>(user) || !confined(user, depth+1, discarded)) return false;
            }
            continue;
        }
        auto *call = dyn_cast<CallBase>(u);
        if (!call || !call->isArgOperand(&use) || call->hasOperandBundles() ||
            call->getMetadata("ros2_stub_call") || call->getMetadata("ros2.registration")) return false;
        if (isa<AnyMemIntrinsic>(call)) continue;
        auto *callee = directTarget(*call);
        if (!callee || callee->isDeclaration() || callee->isInterposable() ||
            callee->isVarArg() || call->getArgOperandNo(&use) >= callee->arg_size()) return false;
        if (!confined(callee->getArg(call->getArgOperandNo(&use)), depth+1, call->use_empty())) return false;
    }
    return true;
}

struct Facts {
    SVF::LLVMModuleSet& mods;
    SVF::SVFIR& pag;
    SVF::AndersenWaveDiff& pta;
    fs::path sources;
    j::Array functions, calls, accesses, stores;
    j::Object values, objectCatalog, mainOrder;
    std::set<SVF::NodeID> catalogued;
    j::Array libraryCalls, callIndex, symbols, callEdges;
    std::map<std::string,unsigned> symbolIds;
    std::map<const DIScope*, std::vector<const Function*>> operators;
    std::set<const Function*> stubTargets;

    unsigned symbol(StringRef name) {
        auto [it, fresh] = symbolIds.emplace(name.str(), symbolIds.size());
        if (fresh) symbols.push_back(name.str());
        return it->second;
    }

    static bool factory(StringRef n) {
        return n.starts_with("_ZN6rclcpp12create_timerI") ||
               n.starts_with("_ZN6rclcpp17create_wall_timerI") ||
               n.starts_with("_ZN6rclcpp4Node17create_wall_timerI") ||
               n.starts_with("_ZN6rclcpp4Node19create_subscriptionI");
    }

    // A callback object and its call operator share an LLVM debug type.
    // Only anonymous local closure types are used to narrow a target.
    void closureEvidence(j::Object& event, const CallBase& c, const Function& callee) {
        auto *sp=callee.getSubprogram();
        if (!sp || !sp->getType()) return;
        unsigned hidden=c.paramHasAttr(0,Attribute::StructRet);
        auto types=sp->getType()->getTypeArray();
        if (types.size()+hidden!=c.arg_size()+1) return;
        j::Object roles;
        for(auto &inst:instructions(callee)) {
            auto *dbg=dyn_cast<DbgVariableIntrinsic>(&inst);
            if (!dbg || !dbg->getVariable()->getArg()) continue;
            auto *var=dbg->getVariable();
            unsigned index=var->getArg()-1+hidden;
            if(index<c.arg_size()) roles[var->getName()]=index;
        }
        event["parameters"]=std::move(roles);
        for(unsigned n=1;n<types.size();++n) {
            auto *type=types[n];
            while(auto *derived=dyn_cast_or_null<DIDerivedType>(type)) type=derived->getBaseType();
            auto *record=dyn_cast_or_null<DICompositeType>(type);
            if(!record || !record->getName().empty() || !isa_and_nonnull<DILocalScope>(record->getScope())) continue;
            auto found=operators.find(record);
            if(found==operators.end() || found->second.size()!=1) continue;
            event["closure_index"]=n-1+hidden;
            event["closure_target"]=found->second.front()->getName();
            auto *actual=c.getArgOperand(n-1+hidden);
            auto *load=dyn_cast<LoadInst>(actual);
            auto *storage=load ? load->getPointerOperand() : actual;
            j::Array captures;
            if(storage->getType()->isPointerTy()) {
                auto *base=getUnderlyingObject(storage);
                if(isa<AllocaInst>(base)) {
                    event["closure_storage"]=id(base);
                    std::set<std::string> captured;
                    for(auto& instruction:instructions(c.getFunction())) {
                        auto* st=dyn_cast<StoreInst>(&instruction);
                        if(st && st->getValueOperand()->getType()->isPointerTy()
                           && getUnderlyingObject(st->getPointerOperand())==base)
                            captured.insert(id(st->getValueOperand()));
                    }
                    for(auto& v:captured) captures.push_back(v);
                }
            }
            event["captures"]=std::move(captures);
        }
    }

    // A literal member address sometimes reaches a call as an integer word
    // loaded from a local aggregate. Record the literal as may-evidence only.
    void literalFunctions(const Constant* c, std::set<std::string>& names) {
        if(auto *fn=dyn_cast<Function>(c)) { names.insert(fn->getName().str()); return; }
        if(!isa<ConstantStruct>(c) && !isa<ConstantExpr>(c)) return;
        for(auto &op:c->operands())
            if(auto *part=dyn_cast<Constant>(op.get())) literalFunctions(part,names);
    }
    std::map<const Value*, std::string> ids;


    std::string id(const Value* v) {
        if (auto *c = dyn_cast<ConstantInt>(v)) return "#" + std::to_string(c->getLimitedValue());
        auto it = ids.find(v);
        if (it != ids.end()) return it->second;
        std::string key = "v" + std::to_string(ids.size());
        if (auto *f = dyn_cast<Function>(v)) key = f->getName().str();
        if (isa<ConstantPointerNull>(v)) key = "null";
        ids.emplace(v,key);
        j::Object props{{"ctx",nullptr},{"points_to_status","no_node"},{"objects",j::Array{}},{"bases",j::Array{}}};
        if (v->getType()->isPointerTy() && mods.hasValueNode(v)) {
            auto n = mods.getValueNode(v);
            std::set<unsigned> bases;
            j::Array objects;
            for (auto obj : pta.getPts(n)) {
                auto base = pag.getBaseObjVar(obj);
                bases.insert(base);
                if (pag.isBlkObj(base)) props["has_black_hole"]=true;
                objects.push_back((int64_t)obj);
                if (catalogued.insert(obj).second)
                    objectCatalog[std::to_string(obj)] = j::Object{{"id",(int64_t)obj},{"base",(int64_t)base},
                        {"kind",SVF::SVFUtil::isa<SVF::GepObjVar>(pag.getGNode(obj)) ? "field" : "base"},{"ctx",nullptr}};
            }
            props["points_to_status"] = objects.empty() ? "empty" : "resolved";
            props["objects"] = std::move(objects);
            j::Array a;
            for (auto b : bases) a.push_back((int64_t)b);
            props["bases"] = std::move(a);
            props["svf"] = (int64_t)n;
        }
        if (auto *a = dyn_cast<AllocaInst>(v)) {
            props["isolated_bind_slot"]=isolatedBindSlot(*a);
            props["alloca"] = a->getFunction()->getName();
            if (auto *record = dyn_cast<StructType>(a->getAllocatedType()); record && record->hasName())
                props["allocated_type"] = record->getName();
            j::Array uses;
            bool privateSlot=true;
            for (auto* u:a->users()) {
                if(isa<DbgInfoIntrinsic>(u)) continue;
                if(auto* c=dyn_cast<CallBase>(u)) {
                    auto* callee=directTarget(*c);
                    if(c->getCalledOperand()==a || c->hasOperandBundles())
                        uses.push_back(j::Object{{"op","indirect or bundled use"}});
                    for(unsigned k=0;k<c->arg_size();++k)
                        if(c->getArgOperand(k)==a)
                            uses.push_back(j::Object{{"fn",callee?callee->getName():""},{"arg",k}});
                    privateSlot=false;
                } else {
                    uses.push_back(j::Object{{"op",cast<Instruction>(u)->getOpcodeName()}});
                    auto* store=dyn_cast<StoreInst>(u);
                    if(!isa<LoadInst>(u) && !(store && store->getPointerOperand()==a && store->getValueOperand()!=a))
                        privateSlot=false;
                }
            }
            props["uses"]=std::move(uses);
            props["private"]=privateSlot;
            props["stack_confined"]=privateSlot || confined(a);
            props["once_in_main"] = a->getFunction()->getName()=="main" && a->isStaticAlloca();
        }
        if (auto *g = dyn_cast<GlobalVariable>(v)) {
            props["global"] = g->getName();
            props["identified"] = isIdentifiedObject(g);
        }
        values[key] = std::move(props);
        return key;
    }
    static std::string file(const DIFile* loc) {
        return (fs::path(loc->getDirectory().str()) / loc->getFilename().str()).lexically_normal().string();
    }
    static StringRef anchor(const Instruction& i) {
        auto *md = i.getMetadata("ros2.inst_key");
        return md ? cast<MDString>(md->getOperand(0))->getString() : StringRef();
    }
    static j::Object location(const Instruction& i) {
        j::Object loc;
        if (auto dbg=i.getDebugLoc()) {
            loc["file"]=file(dbg->getFile()); loc["line"]=dbg.getLine(); loc["column"]=dbg.getCol();
        }
        return loc;
    }
    void access(Instruction& i, Value* ptr, StringRef kind, bool atomic, int64_t size, std::string site, StringRef role = {}) {
        const auto& dl = i.getModule()->getDataLayout();
        int64_t offset=0;
        auto* base=GetPointerBaseWithConstantOffset(ptr,offset,dl);
        accesses.push_back(j::Object{{"id",site},{"function",i.getFunction()->getName()},
            {"ir_inst_key",anchor(i)},{"access_role",role.empty() ? kind : role},{"ctx",nullptr},{"source",location(i)},{"kind",kind},{"atomic",atomic},{"size",size},
            {"ptr",id(ptr)},{"base",id(base)},{"offset",offset}});
    }
    // Resolve a constant field address of a formal, including Clang -O0's
    // spill/reload. Multiple writes or escaping spill slots stay unknown.
    static const Argument* formalBase(const Value* v, const DataLayout& dl,int64_t& offset) {
        auto *base=GetPointerBaseWithConstantOffset(v,offset,dl);
        if(auto* arg=dyn_cast<Argument>(base)) return arg;
        auto *load=dyn_cast<LoadInst>(base);
        if(!load) return nullptr;
        auto *slot=dyn_cast<AllocaInst>(load->getPointerOperand());
        if(!slot) return nullptr;
        const Argument* found=nullptr;
        for(auto* u:slot->users()) {
            if(isa<DbgInfoIntrinsic>(u) || isa<LoadInst>(u)) continue;
            auto *st=dyn_cast<StoreInst>(u);
            if(found || !st || st->getPointerOperand()!=slot) return nullptr;
            found=dyn_cast<Argument>(st->getValueOperand());
            if(!found) return nullptr;
        }
        return found;
    }
    static bool derivesFromNode(const DICompositeType& type) {
        auto *ns=dyn_cast_or_null<DINamespace>(type.getScope());
        if(type.getIdentifier()=="_ZTSN6rclcpp4NodeE" ||
           (type.getName()=="Node" && ns && ns->getName()=="rclcpp" && !ns->getScope()))
            return true;
        for(auto* element:type.getElements()) {
            auto* base=dyn_cast<DIDerivedType>(element);
            if(!base || base->getTag()!=dwarf::DW_TAG_inheritance) continue;
            auto* parent=dyn_cast_or_null<DICompositeType>(base->getBaseType());
            if(parent && derivesFromNode(*parent)) return true;
        }
        return false;
    }
    void assignmentEffects(CallBase& call,const Function& body,j::Object& event) {
        const auto& dl=body.getParent()->getDataLayout();
        j::Array effects;
        for(auto& inst:instructions(body)) {
            auto record=[&](const Value* ptr,StringRef kind,int64_t size) {
                int64_t offset=0;
                auto* arg=formalBase(ptr,dl,offset);
                if(arg && arg->getArgNo()<call.arg_size())
                    effects.push_back(j::Object{{"argument",arg->getArgNo()},{"offset",offset},
                        {"size",size},{"kind",kind},{"source",location(inst)}});
            };
            if(auto* m=dyn_cast<AnyMemIntrinsic>(&inst)) {
                auto* len=dyn_cast<ConstantInt>(m->getLength());
                int64_t size=len && len->getValue().getActiveBits()<63 ? len->getZExtValue() : -1;
                record(m->getRawDest(),"write",size);
                if(auto* cp=dyn_cast<AnyMemTransferInst>(m)) record(cp->getRawSource(),"read",size);
            } else if(auto *l=dyn_cast<LoadInst>(&inst)) {
                record(l->getPointerOperand(),"read",dl.getTypeStoreSize(l->getType()).getKnownMinValue());
            } else if(auto *st=dyn_cast<StoreInst>(&inst)) {
                record(st->getPointerOperand(),"write",dl.getTypeStoreSize(st->getValueOperand()->getType()).getKnownMinValue());
            }
        }
        event["effects"]=std::move(effects);
    }
    // Recover possible receivers from actual operands whose source-level
    // pointer type matches the addressed method's class. Debug declarations
    // identify the argument spill even when an earlier ABI argument is split.
    j::Array receiverOperands(CallBase& call,const Function& callee,const Function& method) {
        j::Array result;
        auto* sp=method.getSubprogram();
        auto* owner=sp ? dyn_cast_or_null<DICompositeType>(sp->getScope()) : nullptr;
        if(!owner) return result;
        std::set<unsigned> matches;
        for(auto& inst:instructions(callee)) {
            auto* dbg=dyn_cast<DbgVariableIntrinsic>(&inst);
            if(!dbg || !dbg->getVariable()->getArg() || dbg->getNumVariableLocationOps()!=1) continue;
            auto* type=dyn_cast_or_null<DIDerivedType>(dbg->getVariable()->getType());
            if(!type || type->getTag()!=dwarf::DW_TAG_pointer_type || type->getBaseType()!=owner) continue;
            auto* loc=dbg->getVariableLocationOp(0);
            if(auto* arg=dyn_cast_or_null<Argument>(loc)) matches.insert(arg->getArgNo());
            else if(isa_and_nonnull<AllocaInst>(loc))
                for(auto* user:loc->users())
                    if(auto* st=dyn_cast<StoreInst>(user); st && st->getPointerOperand()==loc)
                        if(auto* arg=dyn_cast<Argument>(st->getValueOperand())) matches.insert(arg->getArgNo());
        }
        for(auto n:matches) if(n<call.arg_size()) result.push_back(id(call.getArgOperand(n)));
        return result;
    }
    void scan(Function& f) {
        auto *sp=f.getSubprogram();
        bool app=false;
        // Membership uses path components, not a textual prefix.
        if (sp) {
            auto rel=fs::path(file(sp->getFile())).lexically_relative(sources);
            app=!rel.empty() && *rel.begin()!="..";
        } else app=false;

        bool wrapper=f.getName().starts_with("_ZN6rclcpp4spin");
        bool registers=false;
        if(!app && !factory(f.getName())) {
            for(auto& inst:instructions(f))
                if(auto* c=dyn_cast<CallBase>(&inst))
                    if(auto* fn=directTarget(*c); fn && factory(fn->getName())) { registers=true; break; }
        }
        bool detailed=app || wrapper || registers;
        j::Array index;
        std::set<const BasicBlock*> cyclic;
        if (f.getName()=="main")
            for (auto it=scc_begin(&f); it!=scc_end(&f); ++it)
                if (it.hasCycle()) cyclic.insert(it->begin(), it->end());
        // Export instruction dominance, including exceptional CFG edges.
        // An acyclic dominating block cannot be revisited after the launch.
        if (f.getName()=="main") {
            DominatorTree dom(f);
            for (auto &launch : instructions(f)) {
                auto *call = dyn_cast<CallBase>(&launch);
                auto *fn = call ? directTarget(*call) : nullptr;
                if (!fn || anchor(launch).empty() || cyclic.count(launch.getParent()) ||
                    !dom.isReachableFromEntry(launch.getParent())) continue;
                auto name = fn->getName();
                if (!(name.contains("spin") || name == "pthread_create" ||
                      name.starts_with("_ZNSt6threadC"))) continue;
                j::Array before;
                for (auto &i : instructions(f)) {
                    if (&i != &launch && !anchor(i).empty() && !cyclic.count(i.getParent()) &&
                        dom.dominates(&i,&launch)) before.push_back(anchor(i));
                }
                mainOrder[anchor(launch)] = std::move(before);
            }
        }
        std::set<std::string> callees;
        j::Array formals;
        if (app || stubTargets.count(&f))
            for (auto &arg : f.args())
                if (arg.getType()->isPointerTy())
                    formals.push_back(j::Object{{"index",arg.getArgNo()},{"value",id(&arg)}});
        const auto& dl=f.getParent()->getDataLayout();
        for (auto& i: instructions(f)) {
            std::string site=anchor(i).str();
            if (site.empty() && !isa<GetElementPtrInst>(i)) continue;
            if (auto *c=dyn_cast<CallBase>(&i)) {
                if (!isa<IntrinsicInst>(i) && mods.hasValueNode(&f)) {
                    SVF::CallGraph::FunctionSet targets;
                    pta.getCallGraph()->getCallees(mods.getCallICFGNode(c),targets);
                    auto *direct=directTarget(*c);
                    bool nodeCtor=direct && (direct->getName().starts_with("_ZN6rclcpp4NodeC1E") ||
                                            direct->getName().starts_with("_ZN6rclcpp4NodeC2E"));
                    bool stub = c->getMetadata("ros2_stub_call") != nullptr;
                    bool execCtor=direct && executorConstructor(direct->getName());
                    auto slot=(!direct && targets.empty() && app)?virtualSlot(*c):std::nullopt;
                    bool record=execCtor || detailed || nodeCtor || stub || c->getMetadata("ros2.registration");
                    j::Array edges, targetIds;
                    for (auto *t:targets) {
                        auto name=t->getName();
                        callEdges.push_back(j::Object{{"callsite_key",site},{"caller",f.getName()},
                            {"target",name},{"is_stub_edge",stub},{"is_fork_edge",direct && direct->getName()=="pthread_create" && name!="pthread_create"},{"ctx",nullptr}});
                        callees.insert(name); targetIds.push_back(symbol(name)); if(record) edges.push_back(name);
                    }
                    index.push_back(j::Array{site,direct ? (int64_t)symbol(direct->getName()) : -1,std::move(targetIds)});
                    if(record) {
                        j::Array args;
                        for(auto& a:c->args()) args.push_back(id(a.get()));
                        if (direct && c->arg_size()>=1 &&
                            (direct->getName().starts_with("_ZN6rclcpp4spin") || direct->getName().starts_with("_ZN6rclcpp8Executor8add_nodeE") ||
                             direct->getName().starts_with("_ZN6rclcpp8Executor18add_callback_groupE"))) {
                            auto* arg=c->getArgOperand(direct->getName().starts_with("_ZN6rclcpp4spin") ? 0 : 1);
                            if (mods.hasValueNode(arg) && values.getObject(id(arg))) {
                                std::set<unsigned> managed;
                                auto readManaged=[&](SVF::NodeID slot) {
                                    for (auto obj:pta.getPts(slot)) managed.insert(pag.getBaseObjVar(obj));
                                };
                                for (auto slot:pta.getPts(mods.getValueNode(arg))) {
                                    readManaged(slot);
                                    if (slot!=pag.getBaseObjVar(slot)) continue;
                                    for (auto field:pag.getAllFieldsObjVars(slot)) {
                                        auto* gep=SVF::SVFUtil::dyn_cast<SVF::GepObjVar>(pag.getGNode(field));
                                        if (gep && gep->getConstantFieldIdx()==0) readManaged(field);
                                    }
                                }
                                j::Array objects;
                                for (auto obj:managed) objects.push_back((int64_t)obj);
                                (*values.getObject(id(arg)))["pointee_contents_bases"]=std::move(objects);
                            }
                        }
                        j::Object event{{"is_stub_edge",stub},{"ir_inst_key",site},{"id",site},{"function",f.getName()},{"source",location(i)},
                            {"once_in_main",f.getName()=="main" && !cyclic.count(i.getParent())},
                            {"direct",direct?direct->getName():""},{"targets",std::move(edges)},
                            {"args",std::move(args)},{"sret",c->arg_size() && c->paramHasAttr(0,Attribute::StructRet)}};
                        if(slot) {
                            const auto &api=methods.at(*slot);
                            event["virtual_slot"]=*slot;
                            event["virtual_kind"]=api.kind;
                            event["virtual_callee"]="rclcpp::Executor::"+api.method;
                            event["virtual_receiver"]=id(c->getArgOperand(0));
                        }
                        if(nodeCtor) {
                            event["node_constructor"]=true;
                            auto *sp=f.getSubprogram();
                            auto *owner=sp ? dyn_cast_or_null<DICompositeType>(sp->getScope()) : nullptr;
                            int64_t offset=0;
                            auto *arg=formalBase(c->getArgOperand(0),dl,offset);
                            if(arg && arg->getArgNo()==0 && offset==0 &&
                               (f.getName().starts_with("_ZN6rclcpp4NodeC1E") || f.getName().starts_with("_ZN6rclcpp4NodeC2E")))
                                event["delegating_node_constructor"]=true;
                            if(owner && arg && arg->getArgNo()==0 && offset==0 && derivesFromNode(*owner))
                                event["node_type_symbol"]=owner->getIdentifier();
                        }
                        if(direct && factory(direct->getName())) closureEvidence(event,*c,*direct);
                        if(app && direct) {
                            std::set<std::string> literals;
                            for(auto& op:c->args()) {
                                auto* load=dyn_cast<LoadInst>(op.get());
                                if(!load || !load->getType()->isIntegerTy()) continue;
                                auto* base=dyn_cast<AllocaInst>(getUnderlyingObject(load->getPointerOperand()));
                                if(!base) continue;
                                for(auto* use:base->users())
                                    if(auto* st=dyn_cast<StoreInst>(use); st && st->getPointerOperand()==base)
                                        if(auto* lit=dyn_cast<Constant>(st->getValueOperand())) literalFunctions(lit,literals);
                            }
                            if(!literals.empty()) {
                                j::Array names;
                                j::Object receivers;
                                for(auto& name:literals) {
                                    names.push_back(name);
                                    if(auto* target=f.getParent()->getFunction(name))
                                        receivers[name]=receiverOperands(*c,*direct,*target);
                                }
                                event["literal_receivers"]=std::move(receivers);
                                event["function_literals"]=std::move(names);
                            }
                            auto *method=direct->getSubprogram();
                            bool assignment=method && method->getName()=="operator=";
                            if(!method) assignment=direct->getName().contains("aSE") && direct->getName().starts_with("_ZN");
                            // Receiver and source may also reference dynamically allocated storage.
                            if(assignment && c->arg_size()==2 && c->getArgOperand(0)->getType()->isPointerTy()) {
                                event["assignment"]=true;
                                event["has_body"]=!direct->isDeclaration();
                                assignmentEffects(*c,*direct,event);
                                if(c->getArgOperand(1)->getType()->isPointerTy()) event["source_pointer"]=true;
                            }
                        }
                        ((app || execCtor) ? calls : libraryCalls).push_back(std::move(event));
                    }
                }
            }
            if (!detailed || i.getMetadata("ros2.synthetic")) continue;
            if (auto *g=dyn_cast<GetElementPtrInst>(&i)) {
                int64_t off=0;
                auto *base=GetPointerBaseWithConstantOffset(g,off,dl);
                if(base!=g) {
                    auto key=id(g); auto b=id(base);
                    (*values.getObject(key))["gep_base"]=b;
                    (*values.getObject(key))["offset"]=off;
                }
            }
            auto bytes=[&](Type* t)->int64_t {
                auto n=dl.getTypeStoreSize(t); return n.isScalable()?-1:(int64_t)n.getFixedValue();
            };
            if (!app) {
                if(auto *s=dyn_cast<StoreInst>(&i); s && s->getValueOperand()->getType()->isPointerTy())
                    stores.push_back(j::Object{{"dst",id(s->getPointerOperand())},{"value",id(s->getValueOperand()->stripPointerCasts())}});
                continue;
            }
            if (auto *l=dyn_cast<LoadInst>(&i))
                access(i,l->getPointerOperand(),"read",l->isAtomic(),bytes(l->getType()),site);
            else if (auto *s=dyn_cast<StoreInst>(&i)) {
                access(i,s->getPointerOperand(),"write",s->isAtomic(),bytes(s->getValueOperand()->getType()),site);
                if(s->getValueOperand()->getType()->isPointerTy())
                    stores.push_back(j::Object{{"dst",id(s->getPointerOperand())},{"value",id(s->getValueOperand()->stripPointerCasts())}});
            } else if (auto *r=dyn_cast<AtomicRMWInst>(&i))
                access(i,r->getPointerOperand(),"read_write",true,bytes(r->getValOperand()->getType()),site);
            else if (auto *x=dyn_cast<AtomicCmpXchgInst>(&i))
                access(i,x->getPointerOperand(),"read_write",true,bytes(x->getCompareOperand()->getType()),site);
            else if (auto *m=dyn_cast<AnyMemIntrinsic>(&i)) {
                auto *len=dyn_cast<ConstantInt>(m->getLength());
                int64_t n=len && len->getValue().getActiveBits()<63?(int64_t)len->getZExtValue():-1;
                access(i,m->getRawDest(),"write",isa<AtomicMemIntrinsic>(m),n,site+".dst","dst");
                if(auto *t=dyn_cast<AnyMemTransferInst>(m))
                    access(i,t->getRawSource(),"read",isa<AtomicMemIntrinsic>(m),n,site+".src","src");
            }
        }
        callIndex.push_back(j::Array{symbol(f.getName()),std::move(index)});
        j::Array edges;
        for(auto& e:callees) edges.push_back(e);
        functions.push_back(j::Object{{"name",f.getName()},{"app",app},{"formals",std::move(formals)},{"address_taken",f.hasAddressTaken()},
            {"callees",std::move(edges)}});
    }
};

int main(int argc,char** argv) {
    if(!std::getenv("RACE_APP_ROOT") || !std::getenv("RACE_FACTS")) return 2;
    if(!readProbe(std::getenv("EXECUTOR_MAP"))) return 2;
    auto files=OptionBase::parseOptions(argc,argv,"ROS2 race facts","input.bc");
    SVF::LLVMModuleSet::buildSVFModule(files);
    auto *mods=SVF::LLVMModuleSet::getLLVMModuleSet();
    SVF::SVFIRBuilder builder;
    auto *pag=builder.build();
    auto *pta=SVF::AndersenWaveDiff::createAndersenWaveDiff(pag);
    Facts facts{*mods,*pag,*pta,fs::absolute(std::getenv("RACE_APP_ROOT")).lexically_normal()};
    for(Module& m:mods->getLLVMModules())
        for(auto& f:m) {
            if(auto* sp=f.getSubprogram(); sp && sp->getName()=="operator()")
                facts.operators[sp->getScope()].push_back(&f);
            for (auto &i : instructions(f))
                if (auto *call = dyn_cast<CallBase>(&i); call && call->getMetadata("ros2_stub_call"))
                    if (auto *target = directTarget(*call)) facts.stubTargets.insert(target);
        }
    bool instrumented=false;
    for(Module& m:mods->getLLVMModules()) {
        if (!m.getNamedMetadata("ros2.stub.module")) continue;
        instrumented=true;
        for(auto& f:m) if(!f.isDeclaration()) facts.scan(f);
    }
    if (!instrumented) { errs()<<"expected instrumented.bc from stub-pass\n"; return 1; }
    std::error_code ec;
    raw_fd_ostream out(std::getenv("RACE_FACTS"),ec);
    if(ec){errs()<<ec.message()<<"\n";return 1;}
    out<<j::Value(j::Object{{"main_order",std::move(facts.mainOrder)},{"call_edges",std::move(facts.callEdges)},{"functions",std::move(facts.functions)},{"calls",std::move(facts.calls)},
        {"library_calls",std::move(facts.libraryCalls)},{"symbols",std::move(facts.symbols)},{"call_index",std::move(facts.callIndex)},
        {"accesses",std::move(facts.accesses)},{"values",std::move(facts.values)},{"object_catalog",std::move(facts.objectCatalog)},{"stores",std::move(facts.stores)}});
    out.flush(); return out.has_error()?1:0;
}
