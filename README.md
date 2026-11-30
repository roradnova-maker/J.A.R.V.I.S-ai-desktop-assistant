# J.A.R.V.I.S-ai-desktop-assistant
# J.A.R.V.I.S. – AI-Powered Desktop Assistant

J.A.R.V.I.S. is a Python-based desktop AI assistant prototype that explores the integration of local Large Language Models (LLMs) with desktop applications. It uses Ollama to run locally hosted Qwen models and provides a foundation for building an interactive, locally powered AI assistant.

> **Project Status:** Prototype – Under Development

## Overview

The project explores how locally running language models can be integrated into a desktop assistant. It aims to provide a foundation for conversational interaction and future extensions such as voice assistance, persistent memory, web access and desktop automation.

## Technologies Used

- **Programming Language:** Python
- **LLM Runtime:** Ollama
- **AI Models:**
  - Qwen 3:4B
  - Qwen 2.5-Coder:1.5B
- **Database:** SQLite (planned / experimental, depending on implementation)

## Key Features

- Integration with locally hosted language models through Ollama.
- Support for switching between available Qwen models.
- Python-based desktop assistant architecture.
- Exploration of conversational AI and local inference.
- Experimental development of additional assistant capabilities.

*Only consider a feature implemented if it is currently working in the published code.*

## Project Goals

- Develop a locally running AI desktop assistant.
- Explore integration of LLMs with Python applications.
- Experiment with conversational memory and context management.
- Explore voice-based interaction and desktop automation.
- Build an extensible architecture for future improvements.

## Models

| Model | Purpose |
| Qwen 3:4B | General conversational AI |
| Qwen 2.5-Coder:1.5B | Code-related assistance |

Both models are intended to be selectable by the user.

## Requirements

- Windows 10/11
- Python 3.x
- Ollama
- Sufficient system resources to run the selected local model


git clone https://github.com/roradnova-maker/jarvis-ai-desktop-assistant.git
cd jarvis-ai-des
