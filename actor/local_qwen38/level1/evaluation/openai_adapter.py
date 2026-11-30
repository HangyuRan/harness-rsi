"""Adapt the upstream visual scorer's request to official OpenAI Responses API."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace


class ResponsesAdapter:
    def __init__(self, client, settings, usage_path):
        self.client, self.settings, self.usage_path = client, settings, usage_path
        self.chat = SimpleNamespace(completions=self)
        self.project = None

    async def close(self):
        await self.client.close()

    async def create(self, *, model, messages, max_tokens):
        inputs=[]
        for message in messages:
            content=[]
            for item in message['content']:
                if item['type']=='text':
                    content.append({'type':'input_text','text':item['text']})
                elif item['type']=='image_url':
                    url=item['image_url']['url']
                    # Upstream labels both JPEG prototypes and PNG captures as PNG.
                    if url.startswith('data:image/png;base64,/9j/'):
                        url=url.replace('data:image/png;', 'data:image/jpeg;',1)
                    content.append({'type':'input_image','image_url':url,'detail':self.settings['image_detail']})
                else:
                    raise ValueError('Unexpected upstream visual input type')
            inputs.append({'role':message['role'],'content':content})
        payload={'model':model,'input':inputs,'max_output_tokens':self.settings['max_output_tokens'],
                 'reasoning':{'effort':self.settings['reasoning_effort']},'store':False}
        record={'at':datetime.now(timezone.utc).isoformat(),'project':self.project,'requested_model':model,
                'max_output_tokens':payload['max_output_tokens'],'reasoning':payload['reasoning']}
        try:
            response=await self.client.responses.create(**payload)
            record.update(response_id=response.id,returned_model=response.model,status=response.status,
                          usage=response.usage.model_dump() if response.usage else None)
            if response.status!='completed' or not response.output_text:
                raise ValueError('Visual response incomplete or empty; not a valid judge result')
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=response.output_text))])
        except Exception as exc:
            record['error_type']=type(exc).__name__
            raise
        finally:
            self.usage_path.parent.mkdir(parents=True,exist_ok=True)
            with self.usage_path.open('a') as f:
                f.write(json.dumps(record)+'\n')
