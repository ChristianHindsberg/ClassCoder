# Strings

A string is a sequence of characters. A string literal uses quotes, either 'Hello' or "Hello". When a string contains digits it is still a string: '123' + 1 is a TypeError, but int('123') + 1 is 124.

The built-in function len gives the length of a string, so len('banana') is 6.

# Looking inside strings

You can get any single character with an index in square brackets. The index starts at zero, so in fruit = 'banana' the value of fruit[1] is 'a'. Indexing past the end, for example 'abc'[5], gives an IndexError.

Strings are immutable: you cannot change a character in place. String methods do not modify the original string; they return a new string.

# Making everything lower case

lower() returns a copy of the string in lower case and upper() returns a copy in upper case:

```python
greet = "Hello Bob"
print(greet.lower())  # hello bob
```

When you search a string you often convert it to lower case first, so the search works regardless of case. The original string is left unchanged.

# Looping through strings

A for loop is a definite loop: it runs once for each character, from left to right, and the iteration variable is taken care of for you.

```python
for letter in "banana":
    print(letter)
```

The iteration variable (letter here) holds the current character on each pass. You can give it any name.

# Comparing strings and the in operator

== checks whether two strings are equal, and == between 'a' and 'A' is False because case matters. The in keyword checks whether one string is inside another and gives True or False: 'n' in 'banana' is True and 'm' in 'banana' is False.

# Counting in a loop

To count something in a loop, set a counter variable to zero before the loop, add one to it inside the loop each time you see what you are counting, and look at it after the loop. If you set the counter to zero inside the loop it starts over on every pass.

# Conditional execution

An if statement runs its indented block only when its condition is True. The condition ends with a colon. Use elif and else for other cases. Indentation decides which lines belong to the if; a line indented back out runs every time.

# Functions

You define a function with the def keyword, a name, parameters in parentheses and a colon, then an indented body. A parameter is a variable in the function definition; an argument is the value you pass in when you call the function.

The return statement ends the function and sends a value back to the expression that called it. print shows a value on the screen but gives nothing back to the caller.

```python
def greet():
    return "Hello"
```

# Reading input

input() waits for the user to type a line and returns it as a string, without the newline at the end. Each call reads one line.

---
Adapted from "Python for Everybody" by Charles R. Severance, University of Michigan (www.py4e.com), Chapters 3, 4, 5 and 6, under CC BY 4.0. See CREDITS.md.
