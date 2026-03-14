#!/usr/bin/env python3
"""
Build script for World Population Analyzer C++ Core Extension
Cross-platform: Windows (MSVC) + Linux/Mac (GCC/Clang)
"""
from distutils.core import setup, Extension
import sys
import os
import platform

if platform.system() == 'Windows':
    compile_args = ['/std:c++17', '/O2', '/W3', '/EHsc']
    link_args = []
else:
    compile_args = ['-std=c++17', '-O3', '-ffast-math', '-Wall', '-Wno-unused-variable']
    link_args = ['-std=c++17']

pop_core_ext = Extension(
    'pop_core',
    sources=['core_engine.cpp'],
    language='c++',
    extra_compile_args=compile_args,
    extra_link_args=link_args,
)

if __name__ == '__main__':
    setup(
        name='WorldPopulationAnalyzerCore',
        version='2.0.0',
        description='C++ Core Engine for World Population Analyzer',
        ext_modules=[pop_core_ext],
    )
