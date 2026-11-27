# Dictionaries

A list keeps values in order and you look them up by position. A dictionary keeps key-value pairs and you look values up by a key. Dictionary literals use curly braces with key: value pairs, for example {'chuck': 1, 'fred': 42}. An empty dictionary is {} or dict().

```python
cabinet = dict()
cabinet["summer"] = 12
```

Assigning to a key that already exists replaces its value. Since Python 3.7 a dictionary keeps its entries in the order they were inserted, which is not the same as sorted order.

# Dictionary tracebacks

It is an error to look up a key that is not in the dictionary: counts['csev'] on an empty dictionary raises a KeyError. The in operator checks whether a key is in the dictionary without an error.

# Many counters with a dictionary

A common use of a dictionary is counting how often you see something. The first time you see a key it is not in the dictionary yet, so you add it with a count of 1; after that you add one to its count.

# The get method

counts.get(key, default) gives the value for key, or the default when the key is not there, with no traceback. Checking for a key and assuming a default value is so common that get does it in one step, for example counts.get('zqian', 0) is 0 for a name that has not been seen.

# Splitting a line into words

split() breaks a string into a list of words wherever there is whitespace, and treats several spaces as one: 'A lot    of spaces'.split() is ['A', 'lot', 'of', 'spaces']. You can also give a delimiter, for example line.split(';').

# Looping through a dictionary

A for loop over a dictionary goes through its keys; use the key inside the loop to look up each value:

```python
for key in jjj:
    print(key, jjj[key])
```

The items() method gives the key-value pairs instead, so a for loop over items() can use two iteration variables, one for the key and one for the value.

# Finding the largest

To find the entry with the largest value, keep variables for the best key and the best value seen so far. None is a handy starting value that means nothing has been seen yet; compare with is None before comparing numbers.

---
Adapted from "Python for Everybody" by Charles R. Severance, University of Michigan (www.py4e.com), Chapters 8 and 9, under CC BY 4.0. See CREDITS.md.
