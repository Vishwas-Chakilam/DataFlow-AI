"""The code that a model downloaded from DataFlowAI needs to run. It ships beside the model.

    import pickle, pandas as pd
    with open("model.pkl", "rb") as handle:
        model = pickle.load(handle)          # opening a pickle runs code: only open files you trust
    model.predict(pd.read_csv("input.csv", dtype=str))

This package reads your columns as DataFlowAI did in training. It never connects to anything.
"""
