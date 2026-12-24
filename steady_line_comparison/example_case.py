"""Write a synthetic native pandapower case for the two-revision workflow."""
import argparse
from pathlib import Path


def build(path):
    import pandapower as pp

    net = pp.create_empty_network(sn_mva=100)
    pp.create_bus(net, vn_kv=110, index=4)
    pp.create_bus(net, vn_kv=110, index=9)
    pp.create_ext_grid(net, bus=4, vm_pu=1)
    pp.create_load(net, bus=9, p_mw=10, q_mvar=7)
    for index in (10, 20, 30):
        pp.create_line_from_parameters(net, 4, 9, length_km=5, r_ohm_per_km=0.1,
                                       x_ohm_per_km=0.35, c_nf_per_km=0, max_i_ka=1, index=index)
    with Path(path).open("x", encoding="utf-8") as output:
        output.write(pp.to_json(net))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    build(parser.parse_args().destination)
