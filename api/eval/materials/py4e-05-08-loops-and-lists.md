# Lists

A list is a collection: it lets you keep many values in one variable. List constants are written in square brackets with commas between the elements, for example [1, 24, 76]. A list can be empty: []. Elements are numbered from zero, so friends[0] is the first one.

Lists are mutable: you can change an element with the index operator, for example lotto[2] = 28.

# Building a list from scratch

You can start with an empty list and add elements with the append method. The list stays in order and each new element goes at the end:

```python
stuff = list()
stuff.append("book")
```

append changes the list in place and returns None, so do not assign its result back to the list.

# Built-in functions and lists

- len(nums) is the number of elements.
- sum(nums) adds up the elements.
- max(nums) and min(nums) give the largest and smallest element.

These replace loops you would otherwise write yourself. max and min of an empty list raise a ValueError, and dividing by len of an empty list raises ZeroDivisionError.

# Numbers from text

input() always returns a string, even when the user types digits. float() converts a string such as '3.5' to a floating point number and int() converts '42' to an integer. int('3.5') is an error, so use float when the values may have a decimal part.

Division with / always produces a floating point result: 10 / 2 is 5.0. The // operator drops the fractional part.

# While loops

A while loop is an indefinite loop: it keeps going as long as its condition is True. Something in the body has to change, or the loop is an infinite loop:

```python
n = 5
while n > 0:
    n = n - 1
```

# Breaking out of a loop

The break statement ends the current loop and jumps to the statement right after the loop. It is like a loop test that can happen anywhere in the body. A common way to read until the user types a special word is a loop whose condition is always True, with an if inside it that breaks out when the special word arrives. The continue statement skips the rest of the current pass and goes back to the top of the loop.

# Loop idioms

Counting: start a counter at 0 before the loop and add 1 on each pass. Summing: start a total at 0 and add each value to it. An average combines the two and divides once the loop is done.

To find the largest value, keep a variable with the largest value seen so far and replace it whenever the current value is bigger.

---
Adapted from "Python for Everybody" by Charles R. Severance, University of Michigan (www.py4e.com), Chapters 2, 5 and 8, under CC BY 4.0. See CREDITS.md.
