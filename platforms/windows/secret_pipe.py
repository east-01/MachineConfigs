"""Private, per-consumer anonymous pipes. Only the runner invokes op."""
from __future__ import annotations

import base64
import os
import subprocess
import threading
from contextlib import contextmanager, ExitStack


def references(kind, args):
    """The consumer may ask for only these references, once, in this order."""
    if kind == "ssh-authorized-keys":
        parts = [args[1:3] + ([args[3]] if args[3] else []) + [args[4]]]
    elif kind in ("remote-shutdown", "ssh-known-hosts"):
        parts = [args[-3:]]
    elif kind == "wireguard-client-tunnel":
        parts = [args[5:8]]
    elif kind == "smb-share-mount":
        parts = [args[2:4] + [field] for field in args[4:6]]
    else:
        return []
    return ["op://" + "/".join(fields) for fields in parts]


def serve(requests, replies, allowed, read):
    try:
        for ref in allowed:
            line = requests.readline(8192)
            if not line:
                return
            if line.rstrip(b"\r\n") != base64.b64encode(ref.encode()):
                return
            value = read(ref)
            if value is None:
                return
            replies.write(base64.b64encode(value.encode()) + b"\n")
            replies.flush()
    except OSError:
        pass  # Consumer exited. Never report values or raw CLI diagnostics.


@contextmanager
def channel(env, allowed, read):
    """Inherit two handles only at CreateProcess; leave console stdin available."""
    import msvcrt
    with ExitStack() as parent:
        with ExitStack() as child:
            r, w = os.pipe()
            requests = parent.enter_context(os.fdopen(r, "rb"))
            child.callback(os.close, w)
            incoming, outgoing = os.pipe()
            child.callback(os.close, incoming)
            replies = parent.enter_context(os.fdopen(outgoing, "wb"))
            handles = [msvcrt.get_osfhandle(fd) for fd in (w, incoming)]
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            env["MCFG_OP_REQUEST"], env["MCFG_OP_REPLY"] = map(str, handles)
            startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
            yield {"startupinfo": startup}
        # Child ends closed in this process: EOF if a prerequisite fails before a read.
        resources = parent.pop_all()

        def answer():
            with resources:
                serve(requests, replies, allowed, read)

        threading.Thread(target=answer, daemon=True).start()
