// LLVM 18 preprocessing of application-only Jazzy modules.
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/Demangle/Demangle.h"
#include "llvm/BinaryFormat/Dwarf.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/SHA256.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Transforms/Utils/BasicBlockUtils.h"
#include <filesystem>
#include <set>
using namespace llvm;
namespace fs = std::filesystem;

static Function *target(CallBase &c) {
    return dyn_cast<Function>(c.getCalledOperand()->stripPointerCastsAndAliases());
}

struct Parameter {
    DIType *type;
    unsigned index;
};

static Parameter callbackParameter(Function &f) {
    for (Instruction &i : instructions(f)) {
        auto *dbg = dyn_cast<DbgVariableIntrinsic>(&i);
        if (!dbg) continue;
        auto *var = dbg->getVariable();
        if (!var->getArg() || var->getName() != "callback") continue;
        DIType *type = var->getType();
        while (auto *derived = dyn_cast_or_null<DIDerivedType>(type))
            type = derived->getBaseType();
        return {type, var->getArg() - 1u + unsigned(f.hasStructRetAttr())};
    }
    return {nullptr, 0};
}

static bool application(Function &f, const fs::path &sources) {
    auto *sp = f.getSubprogram();
    if (!sp) return false;
    auto path = fs::path(sp->getDirectory().str()) / sp->getFilename().str();
    auto rel = path.lexically_normal().lexically_relative(sources);
    return !rel.empty() && *rel.begin() != "..";
}

// Match the outer callback formal to the reachable GenericTimer specialization
// by source type identity. Other template layers are evidence, never events.
static Function *convergence(Function *factory, DIType *type, StringRef kind) {
    SmallVector<Function *> work{factory};
    SmallPtrSet<Function *, 32> seen;
    while (!work.empty()) {
        auto *f = work.pop_back_val();
        if (!seen.insert(f).second || f->isDeclaration()) continue;
        if (kind == "timer" && f->getName().starts_with("_ZN6rclcpp12GenericTimerI") &&
            f->getSubprogram() && f->getSubprogram()->getName() == "GenericTimer" &&
            callbackParameter(*f).type == type) return f;
        if (((kind == "subscription" && f->getName().starts_with("_ZN6rclcpp23AnySubscriptionCallbackI")) ||
             (kind == "service" && f->getName().starts_with("_ZN6rclcpp18AnyServiceCallbackI"))) &&
             f->getName().contains("3setI") && callbackParameter(*f).type == type) return f;
        for (Instruction &i : instructions(f))
            if (auto *c = dyn_cast<CallBase>(&i))
                if (auto *next = target(*c)) work.push_back(next);
    }
    return nullptr;
}

struct Binding {
    Function *callee = nullptr;
    Value *receiver = nullptr;
    Function *evidence = nullptr;
};

static Function *callOperator(Module &m, DIType *type) {
    Function *op = nullptr;
    for (Function &f : m) {
        auto *sp = f.getSubprogram();
        if (sp && sp->getScope() == type && sp->getName() == "operator()" && !f.isDeclaration()) {
            if (op) return nullptr;
            op = &f;
        }
    }
    return op;
}

// Recover the unique store to a local argument spill before its use.
static Value *stored(Value *slot, CallBase &use, DominatorTree &dom) {
    if (!isa<AllocaInst>(slot)) return nullptr;
    Value *value = nullptr;
    for (User *u : slot->users()) {
        auto *st = dyn_cast<StoreInst>(u);
        if (!st || st->getPointerOperand() != slot) continue;
        if (value || !dom.dominates(st,&use)) return nullptr;
        value = st->getValueOperand();
    }
    return value;
}

static Binding bindObject(Value *object, CallBase &site, Function *proof) {
    DominatorTree dom(*site.getFunction());
    if (!isa<AllocaInst>(object)) return {};
    for (User *u : object->users()) {
        auto *bind = dyn_cast<CallBase>(u);
        if (!bind || !target(*bind) || !target(*bind)->getName().starts_with("_ZSt4bindI") ||
            bind->arg_size()<3 || bind->getArgOperand(0)!=object || !dom.dominates(bind,&site)) continue;
        bool placeholders=true;
        for (unsigned n=3;n<bind->arg_size();++n) {
            auto *arg=dyn_cast<GlobalValue>(bind->getArgOperand(n)->stripPointerCasts());
            placeholders &= arg && arg->getName().contains("placeholders");
        }
        if (!placeholders) continue;
        auto *literal = dyn_cast_or_null<ConstantStruct>(stored(bind->getArgOperand(1),*bind,dom));
        if (!literal || literal->getNumOperands()!=2 || !literal->getOperand(1)->isNullValue()) continue;
        auto *addr = dyn_cast<ConstantExpr>(literal->getOperand(0));
        if (!addr || addr->getOpcode()!=Instruction::PtrToInt) continue;
        auto *method = dyn_cast<Function>(addr->getOperand(0)->stripPointerCastsAndAliases());
        auto *receiver = stored(bind->getArgOperand(2),*bind,dom);
        if (method && receiver && receiver->getType()->isPointerTy())
            return {method, receiver, proof};
    }
    return {};
}

static Binding callbackBinding(CallBase &site, Function &factory, StringRef kind) {
    auto param = callbackParameter(factory);
    if (!param.type || param.index >= site.arg_size()) return {};
    auto *proof = convergence(&factory,param.type,kind);
    if (!proof) return {};
    Value *object = site.getArgOperand(param.index);
    if (auto *fn = dyn_cast<Function>(object->stripPointerCastsAndAliases()))
        return {fn,nullptr,proof};
    if (auto bound = bindObject(object,site,proof); bound.callee) return bound;
    auto *op = callOperator(*site.getModule(),param.type);
    if (!op) return {};
    if (auto *load = dyn_cast<LoadInst>(object); load && kind=="timer") {
        int64_t offset=0;
        object=GetPointerBaseWithConstantOffset(load->getPointerOperand(),offset,site.getModule()->getDataLayout());
        if (offset || !isa<AllocaInst>(object)) return {};
    }
    if (!object->getType()->isPointerTy()) return {};
    if (kind=="timer") {
        auto *slot=dyn_cast<AllocaInst>(object);
        if (!slot || !slot->getAllocatedType()->isStructTy() ||
            site.getModule()->getDataLayout().getTypeAllocSize(slot->getAllocatedType()) !=
            (param.type->getSizeInBits()+7)/8) return {};
    }
    return {op,object,proof};
}

static DIType *unqualified(DIType *t) {
    while (auto *d = dyn_cast_or_null<DIDerivedType>(t)) t=d->getBaseType();
    return t;
}

// A header-only extension can forward an Itanium member pointer as two
// integer words. Use its pointer-typed formal to distinguish the receiver
// from both the extension object's this and the application object.
static Binding extensionMethod(CallBase &site, Function &api, bool &callable) {
    DominatorTree dom(*site.getFunction());
    for (auto &operand : site.args()) {
        auto *load=dyn_cast<LoadInst>(operand.get());
        if (!load || !load->getType()->isIntegerTy(64)) continue;
        auto *literal=dyn_cast_or_null<ConstantStruct>(stored(getUnderlyingObject(load->getPointerOperand()),site,dom));
        if (!literal || literal->getNumOperands()!=2 || !literal->getOperand(1)->isNullValue()) continue;
        auto *word=dyn_cast<ConstantExpr>(literal->getOperand(0));
        if (!word || word->getOpcode()!=Instruction::PtrToInt) continue;
        auto *method=dyn_cast<Function>(word->getOperand(0)->stripPointerCastsAndAliases());
        if (!method || !method->getSubprogram()) continue;
        callable=true;
        SmallPtrSet<Value*,4> receivers;
        for (auto &i : instructions(api)) {
            auto *dbg=dyn_cast<DbgDeclareInst>(&i);
            if (!dbg || !dbg->getVariable()->getArg()) continue;
            auto *type=dyn_cast_or_null<DIDerivedType>(dbg->getVariable()->getType());
            if (!type || type->getTag()!=dwarf::DW_TAG_pointer_type ||
                type->getBaseType()!=method->getSubprogram()->getScope()) continue;
            auto *slot=dbg->getAddress();
            if (!slot) continue;
            for (auto *u : slot->users())
                if (auto *store=dyn_cast<StoreInst>(u); store && store->getPointerOperand()==slot)
                    if (auto *arg=dyn_cast<Argument>(store->getValueOperand()); arg && arg->getArgNo()<site.arg_size())
                        receivers.insert(site.getArgOperand(arg->getArgNo()));
        }
        if (receivers.size()==1) return {method,*receivers.begin(),&api};
    }
    return {};
}

static Binding externalBinding(CallBase &site, bool &callable) {
    DominatorTree dom(*site.getFunction());
    for (auto &arg : site.args()) {
        Value *v=arg.get();
        if (auto *fn=dyn_cast<Function>(v->stripPointerCastsAndAliases())) {
            callable=true;
            return {fn,nullptr,target(site)};
        }
        auto *slot=dyn_cast<AllocaInst>(v);
        if (!slot) continue;
        auto *record=dyn_cast<StructType>(slot->getAllocatedType());
        if (record && record->hasName() && (record->getName().contains("std::function") ||
            record->getName().contains("std::_Bind"))) callable=true;
        if (auto bound=bindObject(slot,site,target(site)); bound.callee) return bound;
        for (User *u : slot->users()) {
            auto *ctor=dyn_cast<CallBase>(u);
            if (!ctor || ctor->arg_size()!=2 || ctor->getArgOperand(0)!=slot ||
                !dom.dominates(ctor,&site)) continue;
            auto *fn=target(*ctor);
            if (!fn || !fn->getName().starts_with("_ZNSt8functionI") || !fn->getSubprogram()) continue;
            for (auto *tp : fn->getSubprogram()->getTemplateParams()) {
                if (auto *op=callOperator(*site.getModule(),unqualified(tp->getType())))
                    return {op,ctor->getArgOperand(1),target(site)};
            }
        }
        for (auto &i : instructions(site.getFunction())) {
            auto *dbg=dyn_cast<DbgDeclareInst>(&i);
            if (!dbg || dbg->getAddress()!=slot) continue;
            if (auto *op=callOperator(*site.getModule(),unqualified(dbg->getVariable()->getType()))) {
                callable=true;
                return {op,slot,target(site)};
            }
        }
    }
    // An erased parameter can arrive without a local constructor in this TU.
    // Preserve an unknown entry when the external signature still exposes it.
    auto symbol=llvm::demangle(target(site)->getName().str());
    StringRef signature(symbol);
    callable |= signature.contains("std::function<") || signature.contains("std::_Bind<") ||
                signature.contains("(*)(") || signature.contains("::*)(");
    return {};
}

// Prove start(unique_ptr_slot) <- unique_ptr_slot(state) <- State_impl ctor(state).
static Binding threadBinding(CallBase &start) {
    DominatorTree dom(*start.getFunction());
    for (Instruction &i : instructions(start.getFunction())) {
        auto *wrap = dyn_cast<CallBase>(&i);
        if (!wrap || wrap->arg_size() != 2 || !dom.dominates(wrap, &start) ||
            wrap->getArgOperand(0) != start.getArgOperand(1)) continue;
        auto *w = target(*wrap);
        if (!w || !w->getName().starts_with("_ZNSt10unique_ptrINSt6thread6_StateE") ||
            !w->getName().contains("C2I")) continue;
        Value *state = wrap->getArgOperand(1);
        for (User *u : state->users()) {
            auto *init = dyn_cast<CallBase>(u);
            if (!init || init->arg_empty() || init->getArgOperand(0) != state ||
                !dom.dominates(init, wrap)) continue;
            auto *ctor = target(*init);
            if (!ctor || !ctor->getName().starts_with("_ZNSt6thread11_State_implI")) continue;
            auto *sp = ctor->getSubprogram();
            if (!sp || !sp->getName().starts_with("_State_impl")) continue;
            for (Function &f : *start.getModule()) {
                auto *method = f.getSubprogram();
                if (method && method->getScope() == sp->getScope() &&
                    method->getName() == "_M_run" && !f.isDeclaration() &&
                    f.arg_size() == 1 && f.getArg(0)->getType() == state->getType())
                    return {&f, state, ctor};
            }
        }
    }
    return {};
}

static void mark(Instruction &i, StringRef name, StringRef value) {
    i.setMetadata(name, MDNode::get(i.getContext(), MDString::get(i.getContext(), value)));
}

static CallInst *insert(CallBase &site, const Binding &binding) {
    Instruction *at = site.getNextNode();
    if (auto *inv = dyn_cast<InvokeInst>(&site)) {
        auto *block = inv->getNormalDest();
        if (block->getSinglePredecessor() != inv->getParent())
            block = SplitEdge(inv->getParent(), block);
        at = &*block->getFirstInsertionPt();
    }
    IRBuilder<> builder(at);
    SmallVector<Value *> args;
    if (binding.receiver) args.push_back(binding.receiver);
    auto *sp=binding.callee->getSubprogram();
    DITypeRefArray types=sp && sp->getType() ? sp->getType()->getTypeArray() : DITypeRefArray();
    for (unsigned i=args.size(); i<binding.callee->arg_size(); ++i) {
        auto *argType=binding.callee->getArg(i)->getType();
        // Each external malloc callsite is a distinct Andersen allocation. The
        // first word of a libstdc++ shared/unique_ptr carries the managed pointer.
        auto *word=builder.getInt64Ty();
        auto alloc=site.getModule()->getOrInsertFunction("malloc",builder.getPtrTy(),word);
        auto allocate=[&](uint64_t bytes) {
            auto *obj=builder.CreateCall(alloc,{builder.getInt64(std::max<uint64_t>(bytes,1))});
            obj->addRetAttr(Attribute::NonNull);
            return obj;
        };
        auto *type=i+1<types.size() ? unqualified(types[i+1]) : nullptr;
        Value *obj=allocate(type ? (type->getSizeInBits()+7)/8 : 1);
        if (auto *ct=dyn_cast_or_null<DICompositeType>(type); ct &&
            (ct->getName().starts_with("shared_ptr<") || ct->getName().starts_with("unique_ptr<"))) {
            auto params=ct->getTemplateParams();
            auto *managed=params.empty() ? nullptr : params[0]->getType();
            // libstdc++ get() loads a struct GEP (0,0). SVF can distinguish
            // that field object from the allocation base even at byte offset zero.
            auto *layout=StructType::get(builder.getPtrTy(),builder.getPtrTy());
            auto *field=builder.CreateStructGEP(layout,obj,0);
            auto *store=builder.CreateStore(allocate(managed ? (managed->getSizeInBits()+7)/8 : 1),field);
            mark(*store,"ros2.synthetic","runtime argument");
        }
        assert(argType->isPointerTy());
        args.push_back(obj);
    }
    auto *call = builder.CreateCall(binding.callee, args);
    call->setCallingConv(binding.callee->getCallingConv());
    call->setDebugLoc(site.getDebugLoc());
    return call;
}

struct Event {
    CallBase *site;
    CallInst *stub;
    Binding binding;
    StringRef kind;
};

static StringRef key(Instruction &i) {
    return cast<MDString>(i.getMetadata("ros2.inst_key")->getOperand(0))->getString();
}

int main(int argc, char **argv) {
    if (argc != 5) { errs() << "usage: stub-pass user.bc sources instrumented.bc metadata.json\n"; return 2; }
    LLVMContext ctx;
    SMDiagnostic diag;
    auto module = parseIRFile(argv[1], diag, ctx);
    if (!module) { diag.print(argv[0], errs()); return 1; }
    std::set<fs::path> paths;
    for (int n : {1,3,4})
        if (!paths.insert(fs::weakly_canonical(argv[n])).second) {
            errs()<<"input, bitcode output and metadata output must be distinct\n";
            return 2;
        }
    if (module->getNamedMetadata("ros2.stub.module")) {
        errs()<<"already instrumented\n";
        return 2;
    }
    auto sources = fs::absolute(argv[2]).lexically_normal();
    SmallVector<Event> events;
    json::Array warnings, pruned, retained, records;
    for (auto &f : *module) {
        SmallVector<CallBase *> sites;
        for (auto &i : instructions(f))
            if (auto *site = dyn_cast<CallBase>(&i)) sites.push_back(site);
        for (auto *site : sites) {
            auto *fn = target(*site);
            if (!fn) continue;
            Binding binding;
            StringRef kind;
            auto name=fn->getName();
            if (application(f,sources)) {
                if (name.starts_with("_ZN6rclcpp4Node17create_wall_timerI") ||
                    name.starts_with("_ZN6rclcpp4Node12create_timerI") ||
                    name.starts_with("_ZN6rclcpp17create_wall_timerI") || name.starts_with("_ZN6rclcpp12create_timerI"))
                    kind="timer";
                if (name.starts_with("_ZN6rclcpp4Node19create_subscriptionI") ||
                    name.starts_with("_ZN6rclcpp19create_subscriptionI")) kind="subscription";
                if (name.starts_with("_ZN6rclcpp4Node14create_serviceI") ||
                    name.starts_with("_ZN6rclcpp14create_serviceI")) kind="service";
                if (!kind.empty()) binding=callbackBinding(*site,*fn,kind);
                else if (name=="pthread_create" && site->arg_size()==4) {
                    kind="pthread";
                    binding={dyn_cast<Function>(site->getArgOperand(2)->stripPointerCastsAndAliases()),
                             site->getArgOperand(3),fn};
                } else if (!fn->isDeclaration() && !application(*fn,sources) &&
                           !name.starts_with("_ZSt") && !name.starts_with("_ZNSt") &&
                           !name.starts_with("_ZN6rclcpp") && !name.starts_with("_ZNKSt")) {
                    bool callable=false;
                    binding=extensionMethod(*site,*fn,callable);
                    if (callable) kind="external";
                } else if (fn->isDeclaration() && !fn->isIntrinsic() &&
                           !name.starts_with("_ZNSt") && !name.starts_with("__")) {
                    bool callable=false;
                    binding=externalBinding(*site,callable);
                    if (callable || binding.callee) kind="external";
                }
            }
            if (name.starts_with("_ZNSt6thread15_M_start_threadE") && site->arg_size()>=2) {
                kind="thread";
                binding=threadBinding(*site);
            }
            if (kind.empty()) continue;
            bool supported=binding.callee && !binding.callee->isDeclaration() &&
                !binding.callee->hasStructRetAttr() && !binding.callee->isVarArg() &&
                llvm::all_of(binding.callee->args(),[](Argument &a){return a.getType()->isPointerTy();});
            events.push_back({site,supported ? insert(*site,binding) : nullptr,binding,kind});
        }
    }
    // Restrict dispatch pruning to specializations with an established binding.
    // Keep all construction, ownership and capture propagation bodies.
    std::set<const DIScope *> modeled;
    for (auto &e : events)
        if (e.stub && (e.kind=="timer" || e.kind=="subscription" || e.kind=="service"))
            modeled.insert(e.binding.evidence->getSubprogram()->getScope());
    std::set<const DIScope *> explicitDispatch;
    for (Function &f : *module) {
        if (!application(f,sources)) continue;
        for (auto &i : instructions(f)) {
            auto *call=dyn_cast<CallBase>(&i);
            auto *fn=call ? target(*call) : nullptr;
            auto *sp=fn ? fn->getSubprogram() : nullptr;
            if (sp && (sp->getName().starts_with("execute_callback") ||
                       sp->getName().starts_with("dispatch") || sp->getName()=="is_steady"))
                explicitDispatch.insert(sp->getScope());
        }
    }
    for (Function &f : *module) {
        if (f.isDeclaration() || !(f.getName().starts_with("_ZN6rclcpp") ||
            f.getName().starts_with("_ZNK6rclcpp") || f.getName().starts_with("_ZN13rclcpp_action") ||
            f.getName().starts_with("_ZNK13rclcpp_action"))) continue;
        auto *sp = f.getSubprogram();
        bool aliased = llvm::any_of(module->aliases(), [&](GlobalAlias &a){return a.getAliaseeObject() == &f;});
        bool dispatch=sp && modeled.count(sp->getScope()) && (sp->getName()=="is_steady" ||
            sp->getName()=="execute_callback" || sp->getName().starts_with("execute_callback_delegate<") ||
            sp->getName()=="dispatch" || sp->getName()=="dispatch_intra_process");
        bool userCall=llvm::any_of(f.users(),[&](User *u){
            auto *c=dyn_cast<CallBase>(u);
            return c && application(*c->getFunction(),sources);
        });
        if (!aliased && dispatch && !userCall && !explicitDispatch.count(sp->getScope())) {
            pruned.push_back(f.getName());
            f.setComdat(nullptr);
            if (f.hasPersonalityFn()) f.setPersonalityFn(nullptr);
            if (f.hasPrefixData()) f.setPrefixData(nullptr);
            if (f.hasPrologueData()) f.setPrologueData(nullptr);
            f.deleteBody();
            f.setLinkage(GlobalValue::ExternalLinkage);
        } else retained.push_back(f.getName());
    }
    for (auto &f : *module) {
        unsigned block = 0;
        for (auto &bb : f) {
            unsigned ordinal = 0;
            for (auto &i : bb) {
                if (isa<CallBase, LoadInst, StoreInst, AtomicCmpXchgInst, AtomicRMWInst>(i) && !isa<DbgInfoIntrinsic>(i))
                    mark(i, "ros2.inst_key", (f.getName()+":bb"+Twine(block)+":i"+Twine(ordinal)).str());
                ++ordinal;
            }
            ++block;
        }
    }
    for (auto &e : events) {
        std::string eventId = ("event:"+key(*e.site)).str();
        mark(*e.site,"ros2.registration",eventId);
        json::Object record{{"event_id",eventId},{"kind",e.kind},{"registration_key",key(*e.site)}};
        if (e.stub) {
            mark(*e.stub,"ros2_stub_call",eventId);
            record["stub_key"]=key(*e.stub);
            record["target"]=e.binding.callee->getName();
            record["binding_constructor"]=e.binding.evidence->getName();
        }
        if (e.kind=="external") record["dispatch_mode"]="unknown_may_sync_or_async";
        if (!e.stub || e.kind=="external")
            warnings.push_back(json::Object{{"code",e.kind=="external" ? "UNMODELED_CALLBACK_API" : "UNRESOLVED_BINDING"},
                {"event_id",eventId},{"api",target(*e.site)->getName()},{"caller",e.site->getFunction()->getName()}});
        records.push_back(std::move(record));
    }
    module->getOrInsertNamedMetadata("ros2.stub.module")->addOperand(MDNode::get(ctx, MDString::get(ctx, "1")));
    if (verifyModule(*module, &errs())) return 1;
    std::error_code ec;
    raw_fd_ostream bc(argv[3],ec);
    if (ec) { errs()<<ec.message(); return 1; }
    WriteBitcodeToFile(*module,bc);
    bc.close();
    if (bc.has_error()) return 1;
    auto bytes = MemoryBuffer::getFile(argv[3]);
    if (!bytes) return 1;
    auto digest = SHA256::hash(arrayRefFromStringRef((*bytes)->getBuffer()));
    raw_fd_ostream meta(argv[4],ec);
    if (ec) return 1;
    meta << formatv("{0:2}",json::Value(json::Object{{"instrumented_sha256",toHex(digest,true)},
        {"events",std::move(records)},{"warnings",std::move(warnings)},{"pruned",std::move(pruned)},
        {"retained",std::move(retained)}})) << "\n";
    meta.close();
    return meta.has_error();
}
