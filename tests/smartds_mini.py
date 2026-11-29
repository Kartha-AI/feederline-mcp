# SPDX-License-Identifier: Apache-2.0
"""A tiny made-up substation laid out like a SMART-DS one: one folder per circuit, substation equipment at the top."""

from dataclasses import replace
from pathlib import Path

from loaders.dss_cim import DssCimLoader, Source
from loaders.smartds import FUSE_LINECODE, circuits

TOP = """Clear
New Circuit.mini bus1=src basekv=69 pu=1.0
New Linecode.oh nphases=3 r1=0.1 x1=0.1 r0=0.3 x0=0.3 units=km
New Linecode.fuse_1_1 nphases=1 r1=0.001 x1=0.001 r0=0.001 x0=0.001 units=km
New Transformer.bank phases=3 windings=2 buses=(src, bus) conns=(wye, wye) kvs=(69, 12.47) kvas=(5000, 5000)
New Line.sb_exit1 bus1=bus bus2=a1 linecode=oh length=0.01 units=km
New Line.sb_exit2 bus1=bus bus2=b1 linecode=oh length=0.01 units=km
Redirect mini--a1/Lines.dss
Redirect mini--b1/Lines.dss
Set Voltagebases=[0.208, 12.47, 69.0]
Calcvoltagebases
"""
CIRCUIT = """New Line.{c}main bus1={c}1 bus2={c}2 linecode=oh length=1 units=km
New Line.fuse({c}) bus1={c}2.1 bus2={c}3.1 phases=1 linecode=fuse_1_1 length=0.001 units=km
New Line.{c}branch bus1={c}3.1 bus2={c}4.1 phases=1 r1=0.5 x1=0.5 length=1 units=km
New Load.{c}load bus1={c}4.1 phases=1 kv=7.2 kw=10 kvar=2
"""


def write(d: Path) -> Source:
    (d / "Master.dss").write_text(TOP)
    for c in "ab":
        (d / f"mini--{c}1").mkdir()
        (d / f"mini--{c}1" / "Lines.dss").write_text(CIRCUIT.format(c=c))
    return Source(key="smartds-mini", region="MINI", label="mini", master=d / "Master.dss", circuits=circuits(d),
                  fuse_linecode=FUSE_LINECODE)


def build(source: Source, fuses: bool = True):
    return DssCimLoader(source if fuses else replace(source, fuse_linecode=None)).build()
