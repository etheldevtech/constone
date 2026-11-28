Backend
Week 1 : Graph API 7/11
Week 2 : AI analyst email (AI marking - Evaluation ) 14/11
Week 3-4 : Form Resource (Catergory , Form Design) - DB design 28/11
Week 5-6 : Ticket Resource (CRUD) - update status - DB Design 12/12
Week 7 : AI Fine tune 19/12
Week 8 : Frontend Design 26/12

AI analyst - Ollama Local LLM
- fetch all catergory : get marking which one is match
- based on that catergory , fill the form
- Since AI generate JSON is disaster, so I would like to ask him to fill the form 1st
  then using function read the form save it to DB

Agent : For Evaluation
 2 Marking agent (Catergory)
 2 Fill Form agent 
 1 similar Agent (Does it 80% similar, if yes pass the most reason , else retry once only)


Comment :
 keyword founding - pairing

 select user/email 
 filter title