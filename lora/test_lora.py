import torch
from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel

base_model_name = "/root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28"
lora_model_path = "/root/lcx/lora/control_lora_model"

# tokenizer
tokenizer = AutoTokenizer.from_pretrained(base_model_name, use_fast=False)

# base model
dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else torch.float16

base_model = AutoModelForCausalLM.from_pretrained(
    base_model_name,
    torch_dtype=dtype,
    device_map="auto"
)
# load lora
model = PeftModel.from_pretrained(base_model, lora_model_path)
model = model.merge_and_unload()
model.eval()

# 测试问题
messages =[
    {"role": "system", "content": "You are a teaching assistant for a control systems course. Provide clear, step-by-step solutions using standard control theory terminology. State assumptions when needed, show key derivations, and highlight the final result and teaching points clearly."},
    {"role": "user", "content": """
# Problem: Gravity-Induced Forcing in a Mass-Spring-Damper System

## Problem Description
 Show that the ordinary differential equation

\[
m\ddot{x} + b\dot{x} + {kx} = {mg}\sin \theta
\]

is a simplified description of the motion of the mass-spring-damper system in Fig. 2.19(b), where \( g \) is the gravitational acceleration and \( {x}_{0} \) is equal to the spring rest length \( {\ell }_{0} \) .
![](images\bo_d5cu23n7aajc7381m4sg_5_316_1016_953_468_0.jpg)
Figure 2.19 
## Subproblems

1. Identify all forces acting on the mass along the direction of motion.
2. Apply Newton’s second law to write the force balance equation.
3. Express the spring force when the displacement is measured from a general reference position \( x_0 \).
4. Show explicitly how choosing \( x_0 = \ell_0 \) simplifies the equation.
5. Interpret the physical meaning of the gravitational term \( mg\sin\theta \).

---

## Additional Information

- The spring obeys Hooke’s law.
- The damper produces a force proportional to velocity.
- Motion is constrained to a single direction along the incline.
- Gravitational acceleration is constant.

---

## Constraints

- Use Newton’s second law explicitly.
- Clearly define displacement variables and reference positions.
- Assume linear spring and viscous damping behavior.
- Provide both mathematical derivation and physical explanation.
    """}
]

text = tokenizer.apply_chat_template(
    messages,
    tokenize=False,
    add_generation_prompt=True
)

inputs = tokenizer(text, return_tensors="pt").to(model.device)

with torch.no_grad():
    outputs = model.generate(
        **inputs,
        max_new_tokens=1024,
        do_sample=False,
        temperature=0.7
    )

result = tokenizer.decode(outputs[0], skip_special_tokens=True)
print(result)