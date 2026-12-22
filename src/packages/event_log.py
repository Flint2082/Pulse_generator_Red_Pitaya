"""The log: what the GUI's Logs panel and the journal show.

Every line is a normal Python logging record. Its level says what it is for:

  ERROR    something is broken
  WARNING  worth a look, such as a request that was refused
  INFO     something happened: a run, new pulses, a loaded bitstream
  DEBUG    details, hidden in the GUI until asked for

and its logger says what it is about: source("RUN") logs lines of source RUN.
Requests are not logged: the GUI makes several a second, and one that changes
something logs a line of its own.
"""

import collections
import itertools
import logging
import time

ROOT = "pulsegen"


def source(name):
    """The logger for lines about one subject: RUN, PULSES, FPGA or SYSTEM."""
    return logging.getLogger(f"{ROOT}.{name}")


def to_console(level=logging.DEBUG):
    """Print the lines as well: to the journal when run as a service."""
    handler = logging.StreamHandler()
    handler.setLevel(level)
    handler.setFormatter(_ConsoleFormatter("%(levelname)-7s %(source)-6s %(message)s"))
    _root().addHandler(handler)


def _root():
    root = logging.getLogger(ROOT)
    root.setLevel(logging.DEBUG)
    root.propagate = False
    return root


class _ConsoleFormatter(logging.Formatter):
    def format(self, record):
        record.source = record.name.rpartition(".")[2]
        return super().format(record)


class EventLog(logging.Handler):
    """Keeps the last lines, numbered, for the GUI."""

    def __init__(self, size=500):
        super().__init__()
        self.lines = collections.deque(maxlen=size)
        self.numbers = itertools.count(1)
        self.run = f"{time.time_ns():x}"     # tells a restarted server, which numbers from 1 again

    def attach(self):
        """Collect the program's own lines, and those of the web server."""
        _root().addHandler(self)
        logging.getLogger("uvicorn.error").addHandler(self)
        logging.getLogger("uvicorn.access").disabled = True

    def emit(self, record):
        own = record.name.startswith(ROOT + ".")
        level = record.levelname if record.levelname != "CRITICAL" else "ERROR"
        if not own and level == "INFO":
            level = "DEBUG"                  # "Started server process", "Waiting for ..."
        self.lines.append({
            "n": next(self.numbers),
            "time": time.time(),
            "mono": time.monotonic(),
            "level": level,
            "source": record.name.rpartition(".")[2] if own else "SYSTEM",
            "message": record.getMessage(),
        })

    def since(self, n=0):
        """The lines after number n, for a page that has the ones up to it. age (s)
        instead of the time: the Red Pitaya has no clock battery, so its time can be
        days off and jump, while the page knows what time it is."""
        now = time.monotonic()
        return [{"n": line["n"], "age": round(now - line["mono"], 3), "level": line["level"],
                 "source": line["source"], "message": line["message"]}
                for line in list(self.lines) if line["n"] > n]

    def text(self):
        """The lines as text, details left out."""
        return [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(line['time']))} "
                f"{line['level']:7} {line['source']:6} {line['message']}"
                for line in list(self.lines) if line["level"] != "DEBUG"]
