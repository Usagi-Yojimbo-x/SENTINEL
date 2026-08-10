from agents.intake_agent import CONFIG_PATH, build_chain, extract_from_pdf
from pathlib import Path
from agents.inventory import walk_inventory
from agents.schema import Extracted
from agents.utils import load_config

# set the paths
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

if __name__ == "__main__":
    Path(HERE / "runs").mkdir(parents=True, exist_ok=True)

    files = walk_inventory(REPO_ROOT / "Raw Files" / "Case1")

    # only pdf files
    pdf_files = [file for file in files if file.kind == "pdf"]

    # Eval scores each document on its own, so the chain is invoked once per
    # file rather than through run_intake, which merges a whole case into one
    # call. Built here once and reused across the loop.
    config = load_config(CONFIG_PATH)
    chain = build_chain(config, Extracted)

    for pdf in pdf_files:
        pages_md, tables_md = extract_from_pdf(pdf, config)
        response = chain.invoke({"text_file": pages_md, "tables": tables_md})

        json_str = response.model_dump_json(indent=2)
        Path(HERE / "runs" / f"{pdf.path.stem}.json").write_text(
            json_str, encoding="utf-8"
        )
