"""Gain control range and meter conversions."""
import math

MAX_GAIN_DB = 24.0
MIN_GAIN_DB = -24.0


def db_to_lin(db):
    return 10.0 ** (db / 20.0)


def lin_to_db(x):
    return 20.0 * math.log10(max(x, 1e-9))
