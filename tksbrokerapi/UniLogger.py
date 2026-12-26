# -*- coding: utf-8 -*-
#
# Author: Timur Gilmullin

"""
<a href="https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md" target="_blank"><img src="https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/master/docs/media/TKSBrokerAPI-Logo-neon.png" alt="TKSBrokerAPI-Logo" width="780" /></a>

**T**echnologies · **K**nowledge · **S**cience

[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)

Log to the console by default without redirecting the host's streams.
Use `handler = EnableLogger(path)` to opt into rotating file output and
call `DisableLogger(handler)` in a finally block to release the file.

Current internal logger name for TKSBrokerAPI module is `TKSBrokerAPI-UniLogger`.
"""

# Copyright (c) 2022 Gilmillin Timur Mansurovich
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import sys
import logging.handlers
from contextvars import ContextVar, Token
from copy import copy as _copy


# initialize Main Parent Logger:
UniLogger = logging.getLogger("TKSBrokerAPI-UniLogger")
formatString = "%(filename)-20sL:%(lineno)-5d%(levelname)-8s[%(asctime)s] %(message)s"
formatStringWithTag = "%(filename)-20sL:%(lineno)-5d%(levelname)-8s[%(asctime)s] {tag} %(message)s"
formatter = logging.Formatter(formatString)


def SetLevel(vLevel="ERROR"):
    """
    This procedure setting up UniLogger verbosity level.
    """
    UniLogger.level = logging.NOTSET

    if isinstance(vLevel, str):
        if vLevel == "5" or vLevel.upper() == "CRITICAL":
            UniLogger.level = logging.CRITICAL

        elif vLevel == "4" or vLevel.upper() == "ERROR":
            UniLogger.level = logging.ERROR

        elif vLevel == "3" or vLevel.upper() == "WARNING":
            UniLogger.level = logging.WARNING

        elif vLevel == "2" or vLevel.upper() == "INFO":
            UniLogger.level = logging.INFO

        elif vLevel == "1" or vLevel.upper() == "DEBUG":
            UniLogger.level = logging.DEBUG


class LevelFilter(logging.Filter):
    """
    Class using to set up log level filtering.
    """

    def __init__(self, level):
        """Set the minimum numeric severity accepted by this filter."""

        super().__init__()
        self.level = level

    def filter(self, record):
        """Accept records at or above the configured severity."""

        return record.levelno >= self.level


def EnableLogger(logFile, parentHandler=UniLogger, useFormat=formatter):
    """
    Adding new file logger with rotation.
    """
    maxSizeBytes = 5 * 1024 * 1024  # 5Mb log rotate by default
    logHandler = logging.handlers.RotatingFileHandler(logFile, encoding="UTF-8", maxBytes=maxSizeBytes, backupCount=4)
    logHandler.level = logging.DEBUG  # set up DEBUG verbosity level by default for file logging
    logHandler.addFilter(LevelFilter(logging.DEBUG))

    if useFormat:
        logHandler.setFormatter(useFormat)

    else:
        logHandler.setFormatter(formatter)

    parentHandler.addHandler(logHandler)

    return logHandler


def DisableLogger(handler, parentHandler=UniLogger):
    """
    Disable given file logger.
    """
    if handler:
        handler.flush()
        handler.close()

    if handler in parentHandler.handlers:
        parentHandler.removeHandler(handler)


_COMMAND_LOG: ContextVar[logging.Logger | None] = ContextVar("tksbrokerapi_command_log", default=None)
_DECORATIVE_PREFIXES = frozenset((
    "ℹ️", "⏳", "⚙️", "⚠️", "❌", "❎", "🌐", "💼", "📄", "📈", "📊", "📋",
    "📝", "📤", "🔎", "🔔", "🕒", "🕓", "🚀", "🚫", "🛒", "🛬", "🧐",
))


class _ConsoleHandler(logging.StreamHandler):
    """Adapt diagnostics to the borrowed console's text encoding."""

    def format(self, record: logging.LogRecord) -> str:
        """Keep representable text and escape unsupported data only for this sink."""

        message = super().format(record)
        encoding = getattr(self.stream, "encoding", None)

        if not isinstance(encoding, str) or not encoding:
            return message

        try:
            message.encode(encoding)

        except LookupError:
            return message

        except UnicodeEncodeError:
            record_message = getattr(record, "message", None)
            prefix, _, body = record_message.partition(" ") if isinstance(record_message, str) else ("", "", "")

            if body and prefix in _DECORATIVE_PREFIXES:
                try:
                    prefix.encode(encoding)

                except UnicodeEncodeError:
                    console_record = _copy(record)
                    console_record.msg = body
                    console_record.args = ()
                    message = super().format(console_record)

            return message.encode(encoding, errors="backslashreplace").decode(encoding)

        return message


def _StartCommand(path, level: int | None, tag: str | None) -> Token:
    """Bind a private console and optional rotating file to this invocation only."""

    target = logging.Logger("TKSBrokerAPI-command", logging.DEBUG)
    target.propagate = False
    style = logging.Formatter(formatStringWithTag.format(tag=str(tag).replace("%", "%%"))) if tag else formatter
    console = _ConsoleHandler(streamHandler.stream)
    console.setLevel(streamHandler.level if level is None else level)
    console.setFormatter(style)
    target.addHandler(console)

    if path is not None:
        EnableLogger(path, parentHandler=target, useFormat=style)

    return _COMMAND_LOG.set(target)


def _ShowAccountReport(text: str) -> None:
    """Send a requested CLI report to its console without copying private fields into diagnostics."""

    target = _COMMAND_LOG.get()

    if target is None:
        UniLogger.info(text)

        return

    # Account fields are only authorized for the scoped console.
    for handler in target.handlers:
        if type(handler) is _ConsoleHandler and handler.level <= logging.INFO:
            record = target.makeRecord(target.name, logging.INFO, __file__, 0, text, (), None)
            handler.handle(record)


def _EndCommand(token: Token) -> None:
    """Restore the outer invocation and release only the completed command's sinks."""

    target = _COMMAND_LOG.get()
    _COMMAND_LOG.reset(token)

    for handler in tuple(target.handlers):
        DisableLogger(handler, parentHandler=target)


def _RouteCommand(record: logging.LogRecord) -> bool:
    """Forward command output while retaining application handlers and propagation."""

    target = _COMMAND_LOG.get()

    if target is not None:
        target.handle(record)

    return True


# --- Main init:

SetLevel("DEBUG")  # set up DEBUG verbosity level by default for UniLogger

streamHandler = _ConsoleHandler(sys.stdout)  # initialize STDOUT UniLogger
streamHandler.setFormatter(formatter)  # set formatter for STDOUT UniLogger
streamHandler.level = logging.INFO  # set up INFO verbosity level by default for STDOUT UniLogger
# A command already has its own console. Direct Python calls use the original stream.
streamHandler.addFilter(lambda record: _COMMAND_LOG.get() is None)
UniLogger.addHandler(streamHandler)
UniLogger.addFilter(_RouteCommand)

defaultLogFile = "TKSBrokerAPI.log"
fileLogHandler = None  # Compatibility name. Only EnableLogger opens a file.

sepWide = "-" * 120  # long-long log separator
sepLong = "-" * 80  # long log separator
sepShort = "-" * 40  # short log separator
sepLine = "=--=" * 20  # log part separator
