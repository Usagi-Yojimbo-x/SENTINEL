from pathlib import Path
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel
from agents.utils import load_config, extract_pdf_text, extract_pdf_pages
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from dotenv import load_dotenv
load_dotenv()


# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "agents_config.yml"

# config file
config = load_config(CONFIG_PATH)

# path to policy files
policy_files = REPO_ROOT / "policy"



if __name__ == "__main__":
    chunks = chunk_corpus(policy_files)
    embeddings = GoogleGenerativeAIEmbeddings(
        model="gemini-embedding-2",
        output_dimensionality=768,
    )
    vectors = embeddings.embed_documents(
        [c.page_content for c in chunks]
    )

    print(len(vectors), len(vectors[0]))