"""Run the original mixed-load clients in separate Python processes.

The request scheduler, SQL entry points, read timestamps and witness checks
are shared with the threaded driver. Only the client process layout differs.
"""
from dataclasses import dataclass
import multiprocessing as mp
from multiprocessing.connection import wait
import time

ROOT_BYTES = 32


@dataclass
class SharedClock:
    timestamp: object

    def publish(self):
        self.timestamp.value = time.monotonic()

    def __getitem__(self, index):
        if index != 0:
            raise IndexError(index)
        return self.timestamp.value

    def __bool__(self):
        return self.timestamp.value != 0


class History:
    """Access one model's shared client-observed roots and input indices."""

    def __init__(self, storage, model):
        self.storage = storage
        self.model = model

    def __len__(self):
        return self.storage.counts[self.model]

    def __getitem__(self, version):
        if version < 0:
            version += len(self)
        if not 0 <= version < len(self):
            raise IndexError(version)
        slot = self.model*self.storage.capacity+version
        offset = slot*ROOT_BYTES
        return bytes(self.storage.roots[offset:offset+ROOT_BYTES]), self.storage.cases[self.storage.inputs[slot]]

    def append(self, record):
        address, case = record
        version = len(self)
        if version == self.storage.capacity or len(address)!=ROOT_BYTES:
            raise ValueError('invalid or excessive client history entry')
        slot = self.model*self.storage.capacity+version
        offset = slot*ROOT_BYTES
        self.storage.roots[offset:offset+ROOT_BYTES] = address
        self.storage.inputs[slot] = self.storage.case_index[case.sheet]
        self.storage.counts[self.model] = version+1


class SharedHistories:
    """History access stays under the same external lock as the thread driver."""

    def __init__(self, context, histories, cases, capacity):
        self.cases = cases
        self.case_index = {case.sheet:i for i,case in enumerate(cases)}
        self.capacity = capacity
        self.counts = context.RawArray('i',len(histories))
        self.roots = context.RawArray('B',len(histories)*capacity*ROOT_BYTES)
        self.inputs = context.RawArray('i',len(histories)*capacity)
        for i,history in enumerate(histories):
            for entry in history:
                self[i].append(entry)

    def __len__(self):
        return len(self.counts)

    def __getitem__(self, model):
        if not 0 <= model < len(self):
            raise IndexError(model)
        return History(self,model)


def execute_client(role, index, args, barrier, failed, clock, lock, histories, cases, models, channel):
    from soak_matrix import action, worker

    with channel:
        try:
            result = worker(role,index,args,barrier,failed,clock,
                            lambda conn,step:action(cases,models,histories,lock,args.arm,
                                                    role,index,conn,step,args.trace))
            channel.send((True,result))
        except BaseException as error:
            channel.send((False,repr(error)))
            raise


def run_processes(clients, args, histories, cases, models):
    if args.load!='capped':
        raise ValueError('process clients require the capped workload')
    context = mp.get_context('spawn')
    clock = SharedClock(context.RawValue('d'))
    barrier = context.Barrier(len(clients)+1,action=clock.publish,timeout=120)
    failed = context.Event()
    lock = context.Lock()
    shared = SharedHistories(context,histories,cases,args.seconds+2)
    running = []
    results = []
    try:
        for role,index in clients:
            receiver, sender = context.Pipe(duplex=False)
            process = context.Process(target=execute_client,args=(
                role,index,args,barrier,failed,clock,lock,shared,cases,models,sender))
            process.start()
            sender.close()
            running.append((process,receiver))
        barrier.wait()
        pending = {receiver for _,receiver in running}
        while pending:
            ready = wait(pending,timeout=65+args.seconds)
            if not ready:
                raise TimeoutError('mixed clients did not complete')
            for receiver in ready:
                ok,value = receiver.recv()
                if not ok:
                    raise RuntimeError(value)
                results.append(value)
                pending.remove(receiver)
        for process,_ in running:
            process.join(5)
            if process.exitcode != 0:
                raise RuntimeError(f'client {process.pid} exit code {process.exitcode}')
    finally:
        failed.set()
        for process,receiver in running:
            if process.is_alive():
                process.terminate()
                process.join(5)
            receiver.close()
    return results,shared,clock[0]
