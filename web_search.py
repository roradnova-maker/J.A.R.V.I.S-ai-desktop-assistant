from ddgs import DDGS


def web_search(query):

    try:
        results = DDGS().text(
            query,
            max_results=6
        )

        if not results:
            return ""

        output = []

        for number, result in enumerate(results, start=1):

            title = result.get("title", "")
            url = result.get("href", "")
            body = result.get("body", "")

            output.append(
                f"""
SOURCE {number}

TITLE:
{title}

URL:
{url}

INFORMATION:
{body}
"""
            )

        return "\n".join(output)

    except Exception as e:

        print(f"Web search error: {e}")

        return ""