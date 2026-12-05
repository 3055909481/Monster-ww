if __name__ == "__main__":
    from src.bootstrap import bootstrap

    OK, config = bootstrap(gui_type="web")
    config["gui"] = {
        "type": "web",
        "launch_mode": "pywebview",  # default
    }
    ok = OK(config)
    ok.start()
