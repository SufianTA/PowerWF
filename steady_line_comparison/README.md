# Compare monitored-line decisions across revisions

Run two configured PowerMCP pandapower revisions on the same native network bytes. Each session opens its own copy, takes two specified lines out of service, and assesses the MVA limit on one surviving line using the basic flat-start AC Newton profile. This workflow checks the verdict against the sending and receiving terminal powers. Whole-network safety and dispatch feasibility require additional checks.

## Run the synthetic example

The example uses two buses and three parallel lines labeled 10, 20 and 30. After opening 10 and 20, line 30 supplies a 10 MW, 7 MVAr load. Its apparent power exceeds the example's 10 MVA limit.

Use Python 3.10+ and install `mcp>=2,<3` for the client. Each server needs its own PowerMCP pandapower environment, with the `assess_line_mva_after_outages` and `load_network` tools. Run from the PowerWF repository root. Use the server Python environment, which includes pandapower, to generate the example.

```sh
/path/to/before/python -m steady_line_comparison.example_case parallel.json
python -m steady_line_comparison --case parallel.json --outages 10 20 --monitor 30 --limit-mva 10 \
  --before-server /path/to/before/PowerMCP/pandapower/panda_mcp.py --before-python /path/to/before/python \
  --after-server /path/to/after/PowerMCP/pandapower/panda_mcp.py --after-python /path/to/after/python \
  --before-label original-revision --after-label candidate-revision --output report.json
```

The arguments name two trusted local server scripts. Each session receives an isolated temporary input directory. Both sessions use an exact copy of the same file. The report records its SHA-256 and byte count, the map of native line labels to oriented bus labels, and each server's observed name, version, adjacent Python source hashes and installed package versions when available. The same server can be supplied twice as a repeatability control. Labels alone do not establish independent implementations. Native pandapower table labels are required; adapters starting from another source format must establish its source-to-native row map separately.

## Read the result

For each revision the workflow recomputes the maximum of `hypot(p_from_mw, q_from_mvar)` and `hypot(p_to_mw, q_to_mvar)`. A strict excess over the requested limit is an overload. It checks the returned profile, rating, line IDs, endpoint order, terminal magnitudes, signed limit margin and native verdict. A failure on one side preserves the other side's complete measurement.

| Comparison | Meaning |
|---|---|
| `agreement` | Same verdict and all four signed terminal powers agree within the configured absolute tolerance. |
| `same_verdict_changed_powers` | The verdict stayed the same, but at least one signed quantity changed by more than tolerance. |
| `verdict_flip` | The revisions land on opposite sides of the rating, and both margins exceed tolerance in magnitude. |
| `verdict_flip_near_rating` | A decision changed with at least one reading within tolerance of the threshold. |
| `unassessed` | One revision could not supply a source-consistent measurement. The report records its outcome. |

The default tolerance is 0.00001 for signed terminal differences (MW or MVAr) and for distance to the rating (MVA). A verdict flip identifies a change to investigate. Identifying the erroneous revision requires an independent reference. Exit status is 0 for agreement, 1 for measured changes and 2 for an unassessed comparison. The output path must be new.

## Test

```sh
python -m unittest discover -s tests -p test_steady_line_comparison.py -v
```

To include the real two-session test, set `POWERWF_LINE_MCP_SERVER` to an absolute candidate server script path. Run the tests in a Python environment containing pandapower and the MCP client. Set `POWERWF_LINE_MCP_PYTHON` if the server uses a separate environment. A study application can instead inject its own async `Revision` adapters into `compare_revisions`. The adapters must bind the loaded source and record their provenance.
