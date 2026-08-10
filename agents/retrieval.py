from pathlib import Path
from dotenv import load_dotenv
from langchain_core.vectorstores import InMemoryVectorStore
from agents.utils import load_config, extract_pdf_pages
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_google_genai import GoogleGenerativeAIEmbeddings

load_dotenv()

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "agents_config.yml"
CACHE_DIR = REPO_ROOT / "cache"

# path to policy files
POLICY_FILES = REPO_ROOT / "policy"

# config file
config = load_config(CONFIG_PATH)


def chunk_corpus(files_path: Path) -> list:
    """
    Split the corpus(policy files) into smaller chunks.
    Args:
        files_path: The path to the directory containing the policy files.
    Returns:
        list of Document objects with metadata: {dockey, page}
    """
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=1600,            # chunk size roughly one page
        chunk_overlap=200,
        length_function=len,
        is_separator_regex=False,
    )

    chunked_doc = []
    # iterate over all the pdf files
    for policy in sorted(files_path.glob("*.pdf")):
        # extract text from pdf
        # pagen_text: list(dict(page: int, text: str)
        pagen_text = extract_pdf_pages(policy)
        doc_key = policy.stem

        for page in pagen_text:
            metadata = [{"source": doc_key, "page": page["page"]}]

            texts = text_splitter.create_documents([page["text"]], metadatas=metadata)

            chunked_doc.extend(texts)

    return chunked_doc


def build_index(files_path: Path, out_path: Path, embedding) -> None:
    """
    Build the index for the corpus(policy files).
    Args:
        files_path: The path to the directory containing the policy files.
        out_path: The path to save the index.
        embedding: The embedding model to use for indexing.
    Returns:
        None
    """
    chunks = chunk_corpus(files_path=files_path)

    # check if index exists, if so, skip building
    if out_path.exists():
        print(f"index exists: {out_path} - delete it to rebuild!")
        return

    # create index
    vector_store = InMemoryVectorStore(embedding)
    vector_store.add_documents(chunks)
    vector_store.dump(out_path)


def load_index(index_path: Path, embedding) -> InMemoryVectorStore:
    """
    Load the index from the given path.
    Args:
        index_path: The path to the index file.
        embedding: The model used to embed the documents.

    Returns: InMemoryVectorStore
    """
    return InMemoryVectorStore.load(index_path, embedding)


if __name__ == "__main__":
    index_file = CACHE_DIR / "index" / "index_cache.json"

    # use Gemini Embedding
    gemini_embedding = GoogleGenerativeAIEmbeddings(
        model="gemini-embedding-2",
        output_dimensionality=768,
    )

    build_index(
        files_path=POLICY_FILES, out_path=index_file, embedding=gemini_embedding
    )

    store = load_index(index_file, embedding=gemini_embedding)

    results = store.similarity_search_with_score("자기자본 전액잠식", k=5)

    for doc, score in results:
        print(f"[SIM:{score}] {doc.page_content}\n{doc.metadata}\n\n")
