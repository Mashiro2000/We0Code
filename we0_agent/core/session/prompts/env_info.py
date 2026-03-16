"""env.info — Environment information template with {placeholders}."""

PROMPT = """\
You are powered by the model named {model_id}. The exact model ID is {provider_id}/{model_id}
Here is some useful information about the environment you are running in:
<env>
  Working directory: {working_directory}
  Is directory a git repo: {is_git}
  Platform: {platform}
  Today's date: {today}
</env>
<directories>
  {directories}
</directories>"""
